"""AppTestHarness — async context manager for end-user app testing.

Wires a user's App class into the Hassette test infrastructure with a minimal,
hermetically-validated config. Provides the app instance, bus, scheduler,
api, and states as attributes after entry.

Typical usage::

    config = {"instance_name": "motion_lights", "motion_entity": "binary_sensor.test"}
    async with AppTestHarness(MotionLights, config=config) as harness:
        await harness.set_state("binary_sensor.test", "off")
        await harness.simulate_state_change("binary_sensor.test", new_value="on")
        harness.api.assert_called("turn_on", entity_id="light.kitchen")
"""

import asyncio
import inspect
import re
import shutil
import tempfile
import threading
from collections.abc import Callable, Iterable, Mapping
from contextlib import AsyncExitStack
from logging import getLogger
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generic, TypeVar

import pydantic
from hassette_wire import ResourceStatus
from pydantic import BaseModel
from whenever import Instant, OffsetDateTime, ZonedDateTime

from hassette.api import Api
from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.app.utils import get_app_config_class
from hassette.bus import Bus
from hassette.config.classes import AppManifest
from hassette.core.app_lifecycle_common import ActionOutcomes
from hassette.core.failure_report import describe_exception
from hassette.integration.declarations import EntityState, EntityValue, check_restored
from hassette.resources.base import Resource
from hassette.resources.lifecycle import skip_own_shutdown_hooks
from hassette.scheduler import Scheduler
from hassette.state_manager import StateManager
from hassette.store import AsyncStore
from hassette.testing._factories import clock_stamp, make_state_dict
from hassette.testing._harness import HassetteHarness
from hassette.testing._harness_support import add_note, describe_handler_work, wait_handlers_idle
from hassette.testing._hermetic import HermeticSources
from hassette.testing._integration_simulation import IntegrationSimulationMixin
from hassette.testing._simulation import (
    DEFAULT_SIMULATE_TIMEOUT,
    HarnessPhase,
    SimulationMixin,
)
from hassette.testing._time_control import ManualClock, TimeControlMixin
from hassette.testing.config import WAIT_FOR_READY_TIMEOUT_SECONDS, make_test_config
from hassette.testing.fake_api import FakeApi
from hassette.utils.exception_utils import unwrap_failure

if TYPE_CHECKING:
    from hassette.events import HassStateDict

LOGGER = getLogger(__name__)
AppType = TypeVar("AppType", bound=App)

STARTUP_HANDLER_WAIT_SECONDS = DEFAULT_SIMULATE_TIMEOUT
"""How long ``start_app()`` waits for the handlers startup triggered, before it warns and continues."""


# Each AppConfig class's hermetic subclass is written onto that (user-owned) class itself, so a config class
# defined inside a test is garbage-collected together with its hermetic subclass. A WeakKeyDictionary can't do
# this: the subclass it would hold as a value references the config class through its bases, so the key never dies.
HERMETIC_SUBCLASS_ATTR = "_hassette_hermetic_subclass"
# Guards creating a hermetic subclass, so two threads building the same config class can't each create one.
HERMETIC_SUBCLASS_LOCK = threading.Lock()


class AppConfigurationError(Exception):
    """Raised when the config dict fails validation against the app's AppConfig subclass.

    Attributes:
        app_cls: The App class whose config failed validation.
        original_error: The underlying pydantic ValidationError.
    """

    app_cls: type[App]
    original_error: pydantic.ValidationError

    def __init__(self, app_cls: type[App], original_error: pydantic.ValidationError) -> None:
        self.app_cls = app_cls
        self.original_error = original_error
        count = original_error.error_count()
        errors = original_error.errors()
        # Build a compact summary of the first error
        first = errors[0] if errors else {}
        field = ".".join(str(loc) for loc in first.get("loc", ())) or "<unknown>"
        msg_detail = first.get("msg", "")
        summary = f"{count} validation error{'s' if count != 1 else ''} — field '{field}': {msg_detail}"
        super().__init__(f"AppConfigurationError for {app_cls.__name__}: {summary}")


def get_hermetic_subclass(app_config_cls: type[AppConfig]) -> type[AppConfig]:
    """Return the hermetic subclass of app_config_cls, creating it on first use.

    One subclass per config class: creating one per call would accumulate permanently in
    ``__subclasses__()``. The subclass keeps the config class's own ``extra`` policy.
    """
    # __dict__, not getattr: a config subclass would otherwise inherit its parent's hermetic subclass
    cached = app_config_cls.__dict__.get(HERMETIC_SUBCLASS_ATTR)
    if cached is not None:
        return cached

    with HERMETIC_SUBCLASS_LOCK:
        cached = app_config_cls.__dict__.get(HERMETIC_SUBCLASS_ATTR)
        if cached is not None:
            return cached

        class _HermeticSettings(HermeticSources, app_config_cls):  # pyright: ignore[reportGeneralTypeIssues]
            pass

        setattr(app_config_cls, HERMETIC_SUBCLASS_ATTR, _HermeticSettings)
        return _HermeticSettings


def make_hermetic_config(app_cls: type[App], app_config_cls: type[AppConfig], config_dict: dict[str, Any]) -> AppConfig:
    """Validate config_dict against app_config_cls, reading no environment, ``.env`` or TOML values.

    Safe to call concurrently from several threads or asyncio tasks: each call validates only its own
    config_dict.

    Args:
        app_cls: The App class (used in error messages).
        app_config_cls: The AppConfig subclass to validate against.
        config_dict: Dict of config key/value pairs to validate.

    Returns:
        A validated AppConfig instance.

    Raises:
        AppConfigurationError: If validation fails.
    """
    try:
        return get_hermetic_subclass(app_config_cls)(**config_dict)
    except pydantic.ValidationError as exc:
        raise AppConfigurationError(app_cls, exc) from exc


def synthesize_manifest(app_cls: type[App], instance_name: object) -> AppManifest:
    """Build a minimal AppManifest for app_cls without requiring a real file or TOML config.

    Derives app_key from the class name (snake_case), filename from the source file's parent
    directory, and class_name from __name__. Falls back to Path.cwd() with a warning if
    inspect.getfile() raises TypeError (namespace packages or C extensions).

    Args:
        app_cls: The App subclass to synthesize a manifest for.
        instance_name: The ``instance_name`` value from the test's config, or None when it has none. It goes
            through the same check as a configured app's, so a missing or invalid one fails.

    Returns:
        A synthesized AppManifest.

    Raises:
        AppConfigurationError: *instance_name* is missing or invalid.
    """
    class_name = app_cls.__name__
    # Convert CamelCase to snake_case for app_key
    app_key = re.sub(r"(?<!^)(?=[A-Z])", "_", class_name).lower()

    try:
        source_file = Path(inspect.getfile(app_cls))
        app_dir = source_file.parent
        filename = source_file.name
    except TypeError:
        LOGGER.warning(
            "Could not determine source file for %s (namespace package or C extension). Using cwd() as app_dir.",
            class_name,
        )
        app_dir = Path.cwd()
        filename = f"{app_key}.py"

    full_path = app_dir / filename

    try:
        return AppManifest(
            app_key=app_key,
            filename=filename,
            class_name=class_name,
            app_dir=app_dir,
            full_path=full_path,
            app_config=[{"instance_name": instance_name}],
        )
    except pydantic.ValidationError as exc:
        raise AppConfigurationError(app_cls, exc) from exc


class AppTestHarness(SimulationMixin, IntegrationSimulationMixin, TimeControlMixin, Generic[AppType]):
    """Async context manager that wires an App class into Hassette test infrastructure.

    Provides the app instance, started on entry by default, with access to its bus, scheduler,
    api, and states. Handles teardown in the correct LIFO order via
    AsyncExitStack.

    Usage::

        async with AppTestHarness(MyApp, config={"instance_name": "my_app", "my_setting": "value"}) as harness:
            harness.app      # MyApp instance
            harness.bus      # test Bus
            harness.scheduler  # test Scheduler
            harness.api      # FakeApi: records calls your app makes, answers from the harness's states
            harness.states   # StateManager

    Entering the block starts the app. To seed what its startup code reads, turn that off, arrange, then start it::

        async with AppTestHarness(MyApp, config={"instance_name": "my_app"}, start_app=False) as harness:
            await harness.set_state("binary_sensor.door", "on")
            await harness.start_app()

    One harness serves one ``async with`` block: entering it again raises, and so does every property and method
    except ``app_failures()`` once the block begins to exit.

    Time: the app runs on a virtual clock frozen at ``start_time`` (default: the current wall time). It moves only
    when the test calls ``advance_time`` or ``set_time``, which fire the scheduled jobs, debounces and holds that
    come due.

    Failures: the harness collects every failure the app's code causes for its whole life (a handler, job,
    lifecycle hook or error handler that raised, a task whose exception nobody retrieved) and, when the
    ``async with`` block exits cleanly, raises the first one. Each other failure is attached to it as a note.
    A failure that isn't an ``Exception`` (``pytest.fail()``'s) is raised in preference. When the block itself
    raised, its exception propagates with each collected failure attached as a note. A teardown failure is
    attached the same way to a startup or block failure that's already propagating; otherwise it raises as
    itself. Framework services' failures are logged, never raised. An exception ``start_app()`` raised to the test
    counts as handled, so the exit doesn't raise it again.

    Note:
        Holds no shared app state, so it is safe for sequential tests and across xdist workers.
        Harnesses that overlap in one process (as under ``asyncio.gather``) share the most recently
        started root, so free-function time reads such as ``date_utils.now()`` see that harness's
        clock. See docs/pages/testing/concurrency.md ("Time Control and Concurrency").
    """

    def __init__(
        self,
        app_cls: type[AppType],
        config: Mapping[str, Any],
        *,
        tmp_path: Path | None = None,
        store: Mapping[str, Any] | None = None,
        restored_entities: Mapping[str, EntityValue | ZonedDateTime | OffsetDateTime | EntityState] | None = None,
        start_time: Instant | ZonedDateTime | None = None,
        timezone: str | None = None,
        start_app: bool = True,
    ) -> None:
        """Store args. No resource allocation.

        Args:
            app_cls: The App subclass to instantiate and test.
            config: Config values to validate against app_cls.app_config_cls. Must set
                ``instance_name``, as every configured app instance does.
            tmp_path: Optional directory for Hassette data. Auto-created and cleaned
                up if not provided.
            store: Values to write into the app's store before the app starts, so ``on_initialize``
                reads them. Each is written through ``set()`` with no TTL (the app's
                ``default_store_ttl`` applies) and reads back as JSON, as in production. Read the
                store during the test through ``harness.app.store``.
            restored_entities: What the last run left in the entities the app declares through
                ``self.integration``, by entity key, so ``on_initialize`` reads it from their handles. Each is a
                value, or an ``EntityState`` for one with attributes. Restored as in production: a value the
                app's declaration rejects resets to the default with a warning, and a key the app doesn't declare,
                or declares as a button, is ignored.
            start_time: The harness clock's start time, in effect before ``on_initialize`` runs, so jobs the app
                schedules at startup see it. Defaults to the current wall time. The clock stays frozen there
                until the test calls ``advance_time`` or ``set_time``.
            timezone: IANA timezone for the instance (``HassetteConfig.timezone``): the zone ``now()`` reports
                and ``"HH:MM"`` trigger times resolve in. Defaults to the system timezone.
            start_app: Whether entering the block starts the app. Pass False to arrange states, helpers and API
                stubs first, then call ``start_app()``; a block that ends without that call raises.

        Raises:
            ValueError: A ``restored_entities`` key isn't a valid entity key, or no entity could hold its value.
        """
        self._app_cls = app_cls
        self._config_dict = dict(config)
        self._tmp_path = tmp_path
        self._store_seed = dict(store or {})
        self._restored_entities = {key: check_restored(key, value) for key, value in (restored_entities or {}).items()}
        self._start_time = start_time
        self._timezone = timezone
        self._start_on_entry = start_app

        self._phase = HarnessPhase.NOT_ENTERED
        # Set during __aenter__. The scope outlives the block, for app_failures(); the other two are dropped with it.
        self._scope: AppTestScope | None = None
        self._harness: HassetteHarness | None = None
        self._app: AppType | None = None

    async def __aenter__(self) -> "AppTestHarness[AppType]":
        """Set up the harness and the app; a failed setup unwinds what it acquired and closes the harness.

        Raises:
            RuntimeError: This harness was entered before, whether that block is open, ended or failed to start.
        """
        # Not the phase: it stays NOT_ENTERED while the first entry is still building the root and the app.
        if self._scope is not None:
            raise RuntimeError("AppTestHarness can be entered only once: build a new one for each 'async with' block.")
        scope = AppTestScope("AppTestHarness")
        self._scope = scope

        try:
            await self._setup(scope)
        except BaseException as exc:
            self._phase = HarnessPhase.CLOSED
            try:
                await scope.unwind(exc)
            finally:
                self._drop_references()
            raise

        return self

    async def _setup(self, scope: "AppTestScope") -> None:
        """Execute all setup steps, registering teardown callbacks as we go."""
        harness = await start_harness(
            scope, tmp_path=self._tmp_path, start_time=self._start_time, timezone=self._timezone
        )
        self._app = await construct_app(
            harness, self._app_cls, self._config_dict, store=self._store_seed, api_cls=FakeApi
        )
        harness.integration_service.supply_restored(self._app.integration.instance_key, self._restored_entities)
        self._harness = harness
        self._phase = HarnessPhase.ARRANGING

        if self._start_on_entry:
            await self.start_app()

    async def start_app(self) -> None:
        """Start the app as production does, on a harness built with ``start_app=False``.

        Runs ``on_initialize`` against whatever the test arranged, then waits for the handlers startup triggered,
        as entering the block does by default. The harness refuses seeding, simulation and time control until it
        returns, and for good if it raises: build a new harness to try again. Cancelling this call, as
        ``asyncio.timeout`` does, only stops the wait: ``on_initialize`` keeps running, without the startup timeout,
        until it returns or the block's exit cancels it.

        Raises:
            Exception: Whatever stopped the app from starting, such as the exception ``on_initialize`` raised, as
                itself. The test has then received it, so the block's exit doesn't raise it again.
            RuntimeError: The app was already started, or the harness isn't inside its ``async with`` block.
        """
        if self._phase in (HarnessPhase.STARTED, HarnessPhase.START_UNFINISHED):
            raise RuntimeError(
                "The app was already started, and a harness starts its app once. To start it from the test, build the "
                "harness with start_app=False; to start it again, build a new one."
            )
        harness = self.require_harness()
        assert self._app is not None
        assert self._scope is not None

        # Before the first await, so a start that is cancelled or still running needs no handling of its own.
        self._phase = HarnessPhase.START_UNFINISHED
        try:
            await start_app_instance(harness, self._app)
        except BaseException as exc:
            self._scope.raised_by_start = exc
            raise
        await self._wait_for_startup_handlers(harness)
        # The block can end while a test's own task is still in here, and CLOSED is final.
        if self._phase is HarnessPhase.START_UNFINISHED:
            self._phase = HarnessPhase.STARTED

    @staticmethod
    async def _wait_for_startup_handlers(harness: HassetteHarness) -> None:
        """Let the handlers startup triggered finish, so a test's first line never races them.

        The app's own RUNNING event triggers one in every app that listens for it.

        Bounded, and only a warning when it runs out: a startup handler may wait for something only the test sends.
        Doesn't wait for the app's own tasks, since an app may start one that never ends.
        """
        deadline = asyncio.get_running_loop().time() + STARTUP_HANDLER_WAIT_SECONDS
        if not await wait_handlers_idle(harness, deadline):
            LOGGER.warning(
                "AppTestHarness: the app's startup handlers were still running after %ss (%s); continuing. "
                "Each later drain waits for them too, so a DrainTimeout in this test may come from one of them",
                STARTUP_HANDLER_WAIT_SECONDS,
                describe_handler_work(harness),
            )

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        """Tear down (LIFO), then raise the app's collected failures; see the class docstring.

        Raises:
            RuntimeError: The block didn't raise, and ``start_app()`` never ran. A collected failure that isn't an
                ``Exception`` is raised instead.
        """
        if self._scope is None:
            return
        app_never_started = self._phase is HarnessPhase.ARRANGING
        self._phase = HarnessPhase.CLOSED
        try:
            if app_never_started:
                await self._finish_without_start(self._scope, exc)
            else:
                await self._scope.finish(exc)
        finally:
            self._drop_references()

    async def _finish_without_start(self, scope: "AppTestScope", exc: BaseException | None) -> None:
        """Tear down an app that never started, passing the scope the missing start as a failure to raise."""
        assert self._app is not None
        # The root doesn't own an unstarted app, so its shutdown would leave the tasks of the app and its children
        # running. The app's own shutdown stops them, without its shutdown hooks: on_initialize never ran.
        skip_own_shutdown_hooks(self._app)
        scope.exit_stack.push_async_callback(self._app.shutdown)
        missing_start = RuntimeError(
            f"The block ended without starting {type(self._app).__name__}, so this test never ran it. "
            "Call 'await harness.start_app()', or use make_app to test an app that isn't started."
        )
        await scope.finish(exc, missing_start=missing_start)

    def _drop_references(self) -> None:
        """Let go of the stopped root and app, so nothing reaches them through a closed harness."""
        self._harness = None
        self._app = None

    def app_failures(self) -> list[BaseException]:
        """The collected failures owned by the app under test, in arrival order; still readable after exit."""
        return [] if self._scope is None else self._scope.app_failures()

    @property
    def app(self) -> AppType:
        """The App instance. Before ``start_app()`` it is built but ``on_initialize`` hasn't run.

        Raises:
            RuntimeError: Outside the ``async with`` block. It still answers after a failed ``start_app()``, so a
                test can check what the app did first.
        """
        self.require_phase(HarnessPhase.ARRANGING, HarnessPhase.STARTED, HarnessPhase.START_UNFINISHED)
        assert self._app is not None
        return self._app

    @property
    def bus(self) -> Bus:
        """The test Bus owned by the app."""
        return self.app.bus

    @property
    def scheduler(self) -> Scheduler:
        """The test Scheduler owned by the app."""
        return self.app.scheduler

    @property
    def api(self) -> FakeApi:
        """The app's own ``self.api``: a ``FakeApi`` that records its calls and answers from the harness's states.

        To check a call ``on_shutdown`` makes, save this inside the block; the saved object stays readable after it.
        """
        api = self.app.api
        if not isinstance(api, FakeApi):
            raise RuntimeError(
                f"Expected app.api to be a FakeApi but got {type(api).__name__}. "
                "AppTestHarness builds the app with a FakeApi; this app was not built by it."
            )
        return api

    @property
    def states(self) -> StateManager:
        """The StateManager owned by the app."""
        return self.app.states

    async def set_state(self, entity_id: str, state: str, **attributes: Any) -> None:
        """Seed one entity's state, without running any handler.

        Both ``self.api`` and ``self.states`` read it as soon as this returns. To change a state and run the
        handlers for it, call :meth:`simulate_state_change`.

        Seed what ``on_initialize`` reads before ``start_app()`` (see ``AppTestHarness(start_app=False)``).

        The seeded state's ``last_changed`` and ``last_updated`` are the harness clock's current time. To set those,
        or an attribute called ``entity_id`` or ``state``, use :meth:`set_states`.

        Args:
            entity_id: The entity ID to seed (e.g., "light.kitchen").
            state: The state value (e.g., "on", "off", "25.5").
            **attributes: Entity attribute key/value pairs.

        Raises:
            ValueError: If the entity id isn't valid, or the state is None.
            TimeoutError: If events sent earlier don't reach the state cache in time.
        """
        harness = self.require_harness()
        stamp = clock_stamp(harness.clock)
        await harness.seed_states([make_state_dict(entity_id, state, attributes, stamp, stamp)])

    def seed_helper(self, record: BaseModel) -> None:
        """Seed a stored helper config for tests that read helper CRUD.

        Seed what ``on_initialize`` reads before ``start_app()`` (see ``AppTestHarness(start_app=False)``).

        The record's class decides its domain. It is copied, so changing ``record`` later doesn't change what
        the app reads.

        Args:
            record: A helper Record model instance (e.g., InputBooleanRecord).

        Raises:
            ValueError: If the record's type is not a known helper record type,
                or if a record with the same id is already stored.
        """
        # self.api still answers after a failed start, when seeding must not.
        self.require_harness()
        self.api.helper_store.seed(record)

    async def set_states(self, states: "Iterable[HassStateDict]") -> None:
        """Seed complete states for several entities at once, without running any handler.

        Takes the state dicts Home Assistant sends, which ``make_state_dict`` and its siblings build::

            await harness.set_states([
                make_state_dict("binary_sensor.door", "off", last_changed=an_hour_ago),
                make_light_state_dict("light.kitchen", "on", brightness=200),
            ])

        Timestamps and context in a state are kept. Missing timestamps come from the harness clock, and a missing
        context is generated. If any state is invalid, none is seeded.

        Args:
            states: One state dict per entity.

        Raises:
            ValueError: If a state isn't a dict with a valid entity id, a state and attributes, or if two name the
                same entity.
            TimeoutError: If events sent earlier don't reach the state cache in time.
        """
        await self.require_harness().seed_states(states)


class AppTestScope:
    """One ``async with`` block of an app test: its teardown steps and the failures the app caused during it.

    ``AppTestHarness`` and ``make_app`` each own one per block, so both share one failure contract. Setup code
    registers teardown on ``exit_stack`` as it acquires things; ``sink`` is the root's ``failure_sink``. When setup
    fails, the caller runs ``unwind(exc)``. At the block's exit it runs ``finish(exc)``: ``unwind``, then raising
    the app's first failure when the block itself didn't raise.
    """

    def __init__(self, tool_name: str) -> None:
        """Start with no failures and an empty exit stack.

        Args:
            tool_name: The test tool's name for the notes this scope writes (``"AppTestHarness"``).
        """
        self.tool_name = tool_name
        self.exit_stack = AsyncExitStack()
        self.reported: list[tuple[Resource, BaseException]] = []
        # The exception a start call raised to the test. The sink collected the same object.
        self.raised_by_start: BaseException | None = None
        self.unwound = False

    def sink(self, owner: Resource, exc: BaseException) -> None:
        """``Hassette.failure_sink``: keep every reported failure; ``app_failures`` filters them."""
        self.reported.append((owner, exc))

    def app_failures(self) -> list[BaseException]:
        """The collected failures owned by the app under test (an ``App`` ancestor), in arrival order."""
        return [exc for owner, exc in self.reported if has_app_ancestor(owner)]

    def unhandled_failures(self) -> list[BaseException]:
        """``app_failures`` without the one the test already received from its start call; what an exit reports."""
        return [exc for exc in self.app_failures() if exc is not self.raised_by_start]

    async def unwind(self, exc: BaseException | None) -> None:
        """Close the exit stack (LIFO teardown), then attach the app's unhandled failures as notes.

        ``exc`` is the startup or test-body failure already propagating, if any. It stays the failure the test
        sees: a teardown ``Exception`` becomes a note on it instead of replacing it. A teardown cancellation or
        interrupt still propagates. With no ``exc``, a teardown failure raises as itself. Runs once; a second
        call does nothing.
        """
        if self.unwound:
            return
        self.unwound = True
        try:
            if exc is None:
                await self.exit_stack.aclose()
            else:
                await self.exit_stack.__aexit__(type(exc), exc, exc.__traceback__)
        except Exception as teardown_exc:
            if exc is None:
                attach_failure_notes(teardown_exc, self.unhandled_failures())
                raise
            add_note(exc, f"{self.tool_name} teardown also failed: {describe_exception(teardown_exc)}")
        except BaseException as teardown_exc:
            attach_failure_notes(teardown_exc, self.unhandled_failures())
            raise
        if exc is not None:
            attach_failure_notes(exc, self.unhandled_failures())

    async def finish(self, exc: BaseException | None, *, missing_start: RuntimeError | None = None) -> None:
        """Unwind at the block's exit; when the block didn't raise, raise the app's first unhandled failure.

        ``missing_start`` is the error for a block that never started its app, and counts as the first failure.
        A failure that isn't an ``Exception`` (``pytest.fail()``'s) is raised in preference, with each other
        failure attached as a note. Does nothing on a scope that has already unwound.
        """
        if self.unwound:
            return
        await self.unwind(exc)
        if exc is not None:
            return
        failures = self.unhandled_failures()
        if missing_start is not None:
            failures = [missing_start, *failures]
        if not failures:
            return
        primary = next((f for f in failures if not isinstance(f, Exception)), failures[0])
        attach_failure_notes(primary, [f for f in failures if f is not primary])
        raise primary


async def construct_app(
    harness: HassetteHarness,
    app_cls: type[AppType],
    config: Mapping[str, Any],
    *,
    store: Mapping[str, Any] | None = None,
    api_cls: type[Api] | None = None,
) -> AppType:
    """Build ``app_cls`` on the harness's root for a test, as ``AppFactory`` does in production, without starting it.

    Synthesizes the per-instance manifest, validates ``config`` hermetically against the app's config class, and
    writes ``store`` into the app's store file. ``api_cls`` replaces the app's ``Api`` child (``AppTestHarness``
    passes ``FakeApi``). Neither step touches the App class, so each call owns its manifest. As under
    ``AppFactory``, the app has no parent and isn't one of the root's children, so the root never starts it.

    Raises:
        AppConfigurationError: ``config`` fails validation, or has no valid ``instance_name``.
    """
    config_dict = dict(config)
    manifest = synthesize_manifest(app_cls, config_dict.get("instance_name"))
    app_config = make_hermetic_config(app_cls, get_app_config_class(app_cls), config_dict)
    app = app_cls(
        hassette=harness.hassette,
        app_config=app_config,
        app_key=manifest.app_key,
        app_manifest=manifest,
        _api_cls=api_cls,
    )
    if store:
        await seed_store(app.store.db_path, app.store.default_ttl, store)
    return app


async def start_harness(
    scope: AppTestScope,
    *,
    tmp_path: Path | None,
    start_time: Instant | ZonedDateTime | None,
    timezone: str | None,
) -> HassetteHarness:
    """Start a ``HassetteHarness`` on a ``ManualClock`` for an app under test, its teardown on ``scope``.

    The root's data directory is *tmp_path*, or a temp dir removed at teardown. The harness reports failures to
    ``scope.sink``.
    """
    if tmp_path is not None:
        data_dir = tmp_path
    else:
        data_dir = Path(tempfile.mkdtemp(prefix="hassette_test_"))
        scope.exit_stack.callback(cleanup_tmpdir, data_dir)

    hassette_config = make_test_config(
        data_dir=data_dir,
        timezone=timezone,
        # Shorter than production's default, so a hung on_initialize fails its test quickly.
        lifecycle={"app_startup_timeout_seconds": int(WAIT_FOR_READY_TIMEOUT_SECONDS)},
    )
    harness = HassetteHarness(
        hassette_config,
        clock=ManualClock(start_time, tz=hassette_config.timezone),
        failure_sink=scope.sink,
    )
    # A start that fails partway unwinds itself, so stop() is registered only once the harness is running.
    await harness.start()
    scope.exit_stack.push_async_callback(harness.stop)
    return harness


def cleanup_tmpdir(data_dir: Path) -> None:
    """Remove an auto-created data directory on teardown, logging anything that can't be removed."""
    shutil.rmtree(data_dir, onexc=log_removal_failure)


def log_removal_failure(_func: Callable[..., object], path: str, exc: BaseException) -> None:
    """``shutil.rmtree`` error handler: warn about a path left behind instead of failing teardown."""
    LOGGER.warning("Could not remove test data path %s", path, exc_info=exc)


async def seed_store(db_path: Path, default_ttl: int | None, values: Mapping[str, Any]) -> None:
    """Write *values* into the store file at *db_path* through a standalone ``AsyncStore``, then close it."""
    store = AsyncStore(db_path, default_ttl)
    await store.initialize()
    try:
        for key, value in values.items():
            await store.set(key, value)
    finally:
        await store.close()


def has_app_ancestor(resource: Resource) -> bool:
    """Whether ``resource`` is an ``App`` or sits under one, walking owners up to the first ``App``."""
    current: Resource | None = resource
    while current is not None:
        if isinstance(current, App):
            return True
        parent = current.parent
        # Hassette is its own parent; stop there rather than loop.
        current = parent if parent is not current else None
    return False


async def start_app_instance(harness: HassetteHarness, app: App) -> None:
    """Register ``app`` with the root and start it as production does, raising what stopped it.

    Runs ``AppLifecycleService.initialize_instance`` whole, so a change to production's start reaches the harness.
    From then on the root owns the app: its shutdown stops it.

    Raises:
        Exception: The exception that failed the app's start, with a note naming the app. A failed ``on_initialize``
            raises as itself (``ResourceFailedError.original``) so ``pytest.raises(TheAppsError)`` matches.
        TimeoutError: ``on_initialize`` didn't finish within the startup timeout; the note names the limit.
        RuntimeError: The app was stopped while it was starting.
    """
    registry = harness.app_handler.registry
    lifecycle = harness.app_handler.lifecycle
    name = app.instance_name
    await lifecycle.set_app_status(app.app_key, name, ResourceStatus.NOT_STARTED, app=app)
    outcomes = ActionOutcomes([name])
    await lifecycle.initialize_instance(app, app.class_name, outcomes=outcomes)

    info = registry.resolve_instance_info(app.app_key, name)
    if info is not None and info.status is ResourceStatus.RUNNING:
        return
    label = f"{app.class_name} (app_key={app.app_key!r}, instance={name!r})"
    if info is None or info.error is None:
        reasons = [outcome.reason for outcome in outcomes.finish()]
        raise RuntimeError(f"AppTestHarness: {label} didn't start: {reasons}")
    failure = unwrap_failure(info.error)
    add_note(failure, f"AppTestHarness: {label} failed during startup")
    # The startup timeout's TimeoutError has no message. One the app raised itself arrives wrapped, and the harness's
    # in-memory declaration commit has nothing to time out, so a bare one is the startup timeout's.
    if isinstance(info.error, TimeoutError):
        add_note(failure, f"on_initialize didn't finish within {lifecycle.startup_timeout}s")
    raise failure


def attach_failure_notes(exc: BaseException, failures: list[BaseException]) -> None:
    """Add a note to ``exc`` naming each other collected failure, so none is hidden behind it."""
    for failure in failures:
        if failure is not exc:
            add_note(exc, f"Also failed in the app under test: {describe_exception(failure)}")
