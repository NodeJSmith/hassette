"""AppTestHarness — async context manager for end-user app testing.

Wires a user's App class into the Hassette test infrastructure with a minimal,
hermetically-validated config. Provides the app instance, bus, scheduler,
api_recorder, and states as attributes after entry.

Typical usage::

    config = {"instance_name": "motion_lights", "motion_entity": "binary_sensor.test"}
    async with AppTestHarness(MotionLights, config=config) as harness:
        await harness.simulate_state_change(
            "binary_sensor.test", old_value="off", new_value="on"
        )
        harness.api_recorder.assert_called("turn_on", entity_id="light.kitchen")
"""

import asyncio
import inspect
import re
import shutil
import tempfile
from collections.abc import Mapping
from contextlib import AsyncExitStack
from logging import getLogger
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generic, TypeVar, cast

import pydantic
from pydantic import BaseModel
from pydantic_settings.sources import InitSettingsSource
from whenever import Instant, ZonedDateTime

from hassette import context
from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.app.utils import get_app_config_class
from hassette.bus import Bus
from hassette.config.classes import AppManifest
from hassette.core.failure_report import describe_exception
from hassette.exceptions import ResourceFailedError
from hassette.resources.base import Resource
from hassette.resources.lifecycle import start
from hassette.scheduler import Scheduler
from hassette.state_manager import StateManager
from hassette.store import AsyncStore
from hassette.testing._factories import make_state_dict
from hassette.testing._harness import HassetteHarness
from hassette.testing._harness_support import Timeouts, add_note
from hassette.testing._integration_simulation import IntegrationSimulationMixin
from hassette.testing._simulation import SimulationMixin
from hassette.testing._time_control import ManualClock, TimeControlMixin
from hassette.testing.config import make_test_config
from hassette.testing.recording_api import RECORD_TYPE_TO_DOMAIN, RecordingApi

if TYPE_CHECKING:
    from hassette import Hassette
    from hassette.events import HassStateDict

LOGGER = getLogger(__name__)
EPOCH_TIMESTAMP = "1970-01-01T00:00:00+00:00"
AppType = TypeVar("AppType", bound=App)


# Cache of (hermetic_subclass, init_kwargs_ref) pairs keyed by app_config_cls — avoids
# creating a new subclass per make_hermetic_config call, which would accumulate
# permanently in __subclasses__() and Pydantic's internal model cache.
# Same closure-ref pattern as get_hermetic_hassette_config_cls in config.py (singleton variant).
HERMETIC_CONFIG_CACHE: dict[type[AppConfig], tuple[type[AppConfig], list[dict[str, Any]]]] = {}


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


def get_hermetic_subclass(app_config_cls: type[AppConfig]) -> tuple[type[AppConfig], list[dict[str, Any]]]:
    """Return a cached hermetic subclass of app_config_cls and its config cell.

    The subclass reads init_kwargs from a mutable single-element list (the
    "cell") captured by the ``settings_customise_sources`` closure. The caller
    updates ``cell[0]`` before instantiation — race-free because the cell is
    private to the returned pair and asyncio's cooperative multitasking means
    no ``await`` occurs between the update and the instantiation.

    Returns:
        A ``(hermetic_subclass, cell)`` tuple. ``cell`` is a list whose only
        element is the current ``config_dict``. Set ``cell[0] = new_dict``
        before calling ``hermetic_subclass()`` to control what is validated.
    """
    cached = HERMETIC_CONFIG_CACHE.get(app_config_cls)
    if cached is not None:
        return cached

    # Mutable single-element container that the closure reads from.
    cell: list[dict[str, Any]] = [{}]

    class _HermeticSettings(app_config_cls):  # pyright: ignore[reportGeneralTypeIssues]
        @classmethod
        def settings_customise_sources(cls, settings_cls, **_kwargs):  # pyright: ignore[reportIncompatibleMethodOverride]
            return (InitSettingsSource(settings_cls, init_kwargs=cell[0]),)

    result = (_HermeticSettings, cell)
    HERMETIC_CONFIG_CACHE[app_config_cls] = result
    return result


def make_hermetic_config(app_cls: type[App], app_config_cls: type[AppConfig], config_dict: dict[str, Any]) -> AppConfig:
    """Validate config_dict against app_config_cls using only InitSettingsSource.

    Uses a cached hermetic subclass per app_config_cls to avoid accumulating
    subclass entries in __subclasses__() across repeated calls. The config_dict
    is injected via a closure cell rather than a ClassVar — no shared mutable
    state is visible outside this call.

    Args:
        app_cls: The App class (used in error messages).
        app_config_cls: The AppConfig subclass to validate against.
        config_dict: Dict of config key/value pairs to validate.

    Returns:
        A validated AppConfig instance.

    Raises:
        AppConfigurationError: If validation fails.
    """
    hermetic_cls, cell = get_hermetic_subclass(app_config_cls)
    # Update the cell before instantiation; no await between here and hermetic_cls()
    # so asyncio cooperative multitasking cannot interleave a concurrent caller.
    cell[0] = config_dict

    try:
        return hermetic_cls()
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

    Provides a fully initialized app instance with access to its bus, scheduler,
    api_recorder, and states. Handles teardown in the correct LIFO order via
    AsyncExitStack.

    Usage::

        async with AppTestHarness(MyApp, config={"instance_name": "my_app", "my_setting": "value"}) as harness:
            harness.app      # MyApp instance
            harness.bus      # test Bus
            harness.scheduler  # test Scheduler
            harness.api_recorder  # RecordingApi — records calls your app makes
            harness.states   # StateManager

    Time: the app runs on a virtual clock frozen at ``start`` (default: the current wall time). It moves only
    when the test calls ``advance_time`` or ``set_time``, which fire the scheduled jobs that come due.

    Failures: the harness collects every failure the app's code causes for its whole life (a handler, job,
    lifecycle hook or error handler that raised, a task whose exception nobody retrieved) and, when the
    ``async with`` block exits cleanly, raises the first one. Each other failure is attached to it as a note.
    A failure that isn't an ``Exception`` (``pytest.fail()``'s) is raised in preference. When the block itself
    raised, its exception propagates with each collected failure attached as a note. A teardown failure is
    attached the same way to a startup or block failure that's already propagating; otherwise it raises as
    itself. Framework services' failures are logged, never raised.

    Note:
        Holds no shared mutable state. Each harness synthesizes its own manifest
        and passes it to the app constructor, so concurrent harnesses for the same
        App class are independent — safe for sequential tests, xdist workers, and
        concurrent use via asyncio.gather.
    """

    def __init__(
        self,
        app_cls: type[AppType],
        config: Mapping[str, Any],
        *,
        tmp_path: Path | None = None,
        store: Mapping[str, Any] | None = None,
        start: Instant | ZonedDateTime | None = None,
        timezone: str | None = None,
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
            start: The harness clock's start time, in effect before ``on_initialize`` runs, so jobs the app
                schedules at startup see it. Defaults to the current wall time. The clock stays frozen there
                until the test calls ``advance_time`` or ``set_time``.
            timezone: IANA timezone for the instance (``HassetteConfig.timezone``): the zone ``now()`` reports
                and ``"HH:MM"`` trigger times resolve in. Defaults to the system timezone.
        """
        self._app_cls = app_cls
        self._config_dict = dict(config)
        self._tmp_path = tmp_path
        self._store_seed = dict(store or {})
        self._start = start
        self._timezone = timezone

        # Set during __aenter__
        self._exit_stack: AsyncExitStack | None = None
        self._harness: HassetteHarness | None = None
        self._app: AppType | None = None
        self._failures: list[tuple[Resource, BaseException]] = []

    async def __aenter__(self) -> "AppTestHarness[AppType]":
        """Set up the full harness with LIFO teardown via AsyncExitStack."""
        exit_stack = AsyncExitStack()
        self._exit_stack = exit_stack
        self._failures = []

        try:
            await self._setup(exit_stack)
        except BaseException as exc:
            await self._unwind(exc)
            raise

        return self

    def _collect_failure(self, owner: Resource, exc: BaseException) -> None:
        """``Hassette.failure_sink``: keep every reported failure; the exit read filters them."""
        self._failures.append((owner, exc))

    def app_failures(self) -> list[BaseException]:
        """The collected failures owned by the app under test (an ``App`` ancestor), in arrival order."""
        return [exc for owner, exc in self._failures if has_app_ancestor(owner)]

    async def _setup(self, exit_stack: AsyncExitStack) -> None:
        """Execute all setup steps, registering teardown callbacks as we go."""
        if self._tmp_path is not None:
            data_dir = self._tmp_path
        else:
            data_dir = Path(tempfile.mkdtemp(prefix="hassette_test_"))
            exit_stack.callback(self._cleanup_tmpdir, data_dir)

        hassette_config = make_test_config(data_dir=data_dir, timezone=self._timezone)

        app_config_cls = get_app_config_class(self._app_cls)

        # skip_global_set=True: the ContextVar is set below via context.use() so its reset is always registered.
        harness = (
            HassetteHarness(
                hassette_config,
                clock=ManualClock(self._start, tz=hassette_config.timezone),
                skip_global_set=True,
            )
            .with_bus()
            .with_scheduler()
            .with_state_proxy()
            .with_state_registry()
            .with_integration()
        )
        self._harness = harness
        harness.hassette.failure_sink = self._collect_failure

        # Set the global hassette ContextVar before anything starts, so serve(), its dispatches and every
        # timestamp parsed at startup resolve this instance's clock and timezone. Entered before stop() is
        # registered, so the reset unwinds after stop() and teardown still resolves the instance.
        # context.use(), not set_global_hassette(): the latter returns None when the same instance is already
        # set (e.g., nested harnesses), which would silently skip the reset; context.use() always sets and
        # always registers the reset.
        exit_stack.enter_context(
            context.use(context.HASSETTE_INSTANCE, cast("Hassette", harness.hassette))  # pyright: ignore[reportArgumentType]
        )

        # stop() is registered before start() so a start that fails
        # partway (e.g. a readiness timeout) still restores the task factory and
        # watchdog it already changed — stop() tolerates a partially started harness.
        exit_stack.push_async_callback(harness.stop)
        await harness.start()

        # synthesize_manifest is a pure function of its arguments. make_hermetic_config writes
        # a shared closure cell, but writes and reads it with no await in between, so
        # concurrent harnesses cannot interleave there. Neither path mutates the App class,
        # so each harness owns its own per-instance manifest.
        manifest = synthesize_manifest(self._app_cls, self._config_dict.get("instance_name"))
        validated_config = make_hermetic_config(self._app_cls, app_config_cls, self._config_dict)

        # The manifest is passed per instance, so its app_key is authoritative for
        # the test and no class-level attribute is touched.
        app = self._app_cls(
            hassette=harness.hassette,  # pyright: ignore[reportArgumentType]
            app_config=validated_config,
            app_key=manifest.app_key,
            app_manifest=manifest,
            api_factory=RecordingApi,
        )

        if self._store_seed:
            await seed_store(app.store.db_path, app.store.default_ttl, self._store_seed)

        # Attach the app as a child of the harness Hassette
        harness.hassette.children.append(app)
        app.parent = harness.hassette  # pyright: ignore[reportAttributeAccessIssue]

        self._app = app

        # Registered last so it unwinds first (LIFO): the app shuts down before harness.stop() runs.
        # Wrapped to prevent shutdown exceptions from masking the original test failure.
        exit_stack.push_async_callback(self._safe_app_shutdown, app)

        await start_app(app)
        # The lifecycle commits an instance's declared entities once initialize() has finished (so after the app
        # resource reaches RUNNING, as here) and before the registry's RUNNING write, which the harness doesn't have.
        # The harness starts the app directly, so it commits here.
        await app.integration._commit_declarations()

    @staticmethod
    async def _safe_app_shutdown(app: App) -> None:
        """Shut down the app, logging but not re-raising exceptions.

        Prevents a crashing ``app.shutdown()`` from masking the original test
        failure during ``AsyncExitStack`` teardown.
        """
        try:
            await app.shutdown()
        except Exception:
            LOGGER.warning("AppTestHarness: app.shutdown() raised during teardown", exc_info=True)
        # Backstop for a shutdown that never reached App._shutdown_children() (e.g. its coordinator failed
        # first); after a normal shutdown the store is already closed and this is a no-op.
        try:
            await app.store.close()
        except Exception:
            LOGGER.warning("AppTestHarness: app.store.close() raised during teardown", exc_info=True)

    def _cleanup_tmpdir(self, data_dir: Path) -> None:
        """Remove auto-created tmpdir on teardown."""
        try:
            shutil.rmtree(data_dir, ignore_errors=True)
        except Exception as exc:
            LOGGER.warning("Failed to clean up tmpdir %s: %s", data_dir, exc)

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        """Tear down (LIFO), then raise the app's collected failures; see the class docstring."""
        if self._exit_stack is None:
            return
        await self._unwind(exc)
        if exc is not None:
            return
        failures = self.app_failures()
        if not failures:
            return
        primary = next((f for f in failures if not isinstance(f, Exception)), failures[0])
        attach_failure_notes(primary, [f for f in failures if f is not primary])
        raise primary

    async def _unwind(self, exc: BaseException | None) -> None:
        """Close the exit stack (LIFO teardown), then attach the app's collected failures as notes.

        ``exc`` is the startup or test-body failure already propagating, if any. It stays the failure the test
        sees: a teardown ``Exception`` becomes a note on it instead of replacing it. A teardown cancellation or
        interrupt still propagates. With no ``exc``, a teardown failure raises as itself.
        """
        exit_stack, self._exit_stack = self._exit_stack, None
        if exit_stack is None:
            return
        try:
            if exc is None:
                await exit_stack.aclose()
            else:
                await exit_stack.__aexit__(type(exc), exc, exc.__traceback__)
        except Exception as teardown_exc:
            if exc is None:
                attach_failure_notes(teardown_exc, self.app_failures())
                raise
            add_note(exc, f"AppTestHarness teardown also failed: {describe_exception(teardown_exc)}")
        except BaseException as teardown_exc:
            attach_failure_notes(teardown_exc, self.app_failures())
            raise
        if exc is not None:
            attach_failure_notes(exc, self.app_failures())

    @property
    def app(self) -> AppType:
        """The fully initialized App instance."""
        if self._app is None:
            raise RuntimeError("AppTestHarness is not active — use 'async with AppTestHarness(...) as harness'")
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
    def api_recorder(self) -> RecordingApi:
        """The RecordingApi injected into the app (records calls the app makes)."""
        api = self.app.api
        if not isinstance(api, RecordingApi):
            raise RuntimeError(
                f"Expected app.api to be a RecordingApi but got {type(api).__name__}. "
                "Ensure api_factory=RecordingApi was passed at app construction."
            )
        return api

    @property
    def states(self) -> StateManager:
        """The StateManager owned by the app."""
        return self.app.states

    async def set_state(self, entity_id: str, state: str, **attributes: Any) -> None:
        """Seed an entity's state in the StateProxy.

        Uses make_state_dict() internally with a past sentinel timestamp
        (1970-01-01T00:00:00+00:00) for ``last_updated``. ``StateProxy`` only accepts a
        state-change event whose ``last_updated`` is newer than the cached one, so the
        epoch timestamp lets any later ``simulate_state_change`` for the same entity
        replace the seeded state (each simulated change then stamps itself past the
        stored one; see ``stamp_after_stored``).

        Call ``set_state`` **before** ``simulate_state_change`` for the same entity.
        Seeding writes the cache directly, bypassing that newer-than check, so calling
        ``set_state`` afterward overwrites the simulated state with the seeded value.

        This is for pre-test setup only and does NOT fire bus events.

        Args:
            entity_id: The entity ID to seed (e.g., "light.kitchen").
            state: The state value (e.g., "on", "off", "25.5").
            **attributes: Entity attribute key/value pairs.
        """
        state_dict = cast(
            "HassStateDict",
            make_state_dict(
                entity_id,
                state,
                dict(attributes),
                EPOCH_TIMESTAMP,
                EPOCH_TIMESTAMP,
            ),
        )
        await self.require_harness().seed_state(entity_id, state_dict)

    def seed_helper(self, record: BaseModel) -> None:
        """Seed a stored helper config for tests that read helper CRUD.

        Domain is derived from the record class. Passing a record of a type
        not registered in RECORD_TYPE_TO_DOMAIN raises ValueError immediately.

        The record is deep-copied before storage, so later mutations of the
        caller's `record` object will not leak into harness state — matching
        the isolation guarantees of ``list_*`` / ``create_*`` / ``update_*``.

        Args:
            record: A helper Record model instance (e.g., InputBooleanRecord).

        Raises:
            ValueError: If the record's type is not a known helper record type,
                or if a record with the same id is already seeded.
        """
        try:
            domain, _deep_copy = RECORD_TYPE_TO_DOMAIN[type(record)]
        except KeyError as exc:
            raise ValueError(
                f"Unknown helper record type: {type(record).__name__}. "
                f"Expected one of: {sorted(t.__name__ for t in RECORD_TYPE_TO_DOMAIN)}"
            ) from exc
        if record.id in self.api_recorder.helpers.helper_definitions[domain]:  # pyright: ignore[reportAttributeAccessIssue]
            raise ValueError(
                f"A {type(record).__name__} with id={record.id!r} is already seeded. "  # pyright: ignore[reportAttributeAccessIssue]
                f"Use a unique id or call harness.api_recorder.reset() first."
            )
        # Deep-copy to isolate the harness store from later caller-side mutations.
        # Shallow copy is insufficient for InputSelectRecord because of options: list[str].
        self.api_recorder.helpers.helper_definitions[domain][record.id] = record.model_copy(  # pyright: ignore[reportAttributeAccessIssue]
            deep=True
        )

    async def set_states(self, states: dict[str, str | tuple[str, dict]]) -> None:
        """Seed multiple entities at once.

        Example::

            await harness.set_states({
                "light.kitchen": "on",
                "sensor.temp": ("25.5", {"unit_of_measurement": "°C"}),
            })

        Args:
            states: Dict mapping entity_id to state string or (state, attrs) tuple.
        """
        for entity_id, value in states.items():
            if isinstance(value, tuple):
                state, attrs = value
                await self.set_state(entity_id, state, **attrs)
            else:
                await self.set_state(entity_id, value)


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


async def start_app(app: App) -> None:
    """Start ``app`` and wait for its initialization attempt to finish.

    Waits on the attempt's own task rather than polling for RUNNING, so a failed ``on_initialize`` raises at once.

    Raises:
        BaseException: The exception the app's initialization raised (``ResourceFailedError.original``), with a
            note naming the app. Raised as itself so ``pytest.raises(TheAppsError)`` matches.
        TimeoutError: The attempt didn't finish within ``Timeouts.WAIT_FOR_READY``. It keeps running; harness
            teardown shuts the app down.
    """
    attempt = start(app)
    if attempt is None:
        # start() returns None only when called off the loop thread, where it redispatches and can't be joined.
        raise RuntimeError("AppTestHarness must start the app on the event loop thread")
    try:
        # Shielded: a timeout ends the wait, not the attempt, which teardown's shutdown then handles.
        await asyncio.wait_for(asyncio.shield(attempt), timeout=Timeouts.WAIT_FOR_READY)
        return
    except TimeoutError:
        raise TimeoutError(
            f"Timed out waiting for {app.class_name} to finish initializing after {Timeouts.WAIT_FOR_READY}s"
        ) from None
    except ResourceFailedError as exc:
        failure = exc.original
    # Raised outside the except block so the app's exception keeps its own __cause__/__context__.
    add_note(
        failure,
        f"AppTestHarness: {app.class_name} (app_key={app.app_key!r}, instance={app.instance_name!r})"
        " failed during startup",
    )
    raise failure


def attach_failure_notes(exc: BaseException, failures: list[BaseException]) -> None:
    """Add a note to ``exc`` naming each other collected failure, so none is hidden behind it."""
    for failure in failures:
        if failure is not exc:
            add_note(exc, f"Also failed in the app under test: {describe_exception(failure)}")
