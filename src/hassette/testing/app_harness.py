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

See design/specs/025-end-user-test-utils/design.md for architecture details.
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

from hassette import context
from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.app.utils import get_app_config_class
from hassette.bus import Bus
from hassette.config.classes import AppManifest
from hassette.resources.lifecycle import start
from hassette.resources.shutdown_outcome import ShutdownOutcome, ShutdownResult
from hassette.scheduler import Scheduler
from hassette.state_manager import StateManager
from hassette.store import AsyncStore
from hassette.testing._factories import make_state_dict
from hassette.testing._harness import HassetteHarness
from hassette.testing._harness_support import Timeouts, failure_from_reports, format_failure_note
from hassette.testing._integration_simulation import IntegrationSimulationMixin
from hassette.testing._simulation import SimulationMixin
from hassette.testing._time_control import TimeControlMixin
from hassette.testing.config import make_test_config
from hassette.testing.exceptions import DrainTimeout, HandlerError
from hassette.testing.recording_api import RECORD_TYPE_TO_DOMAIN, RecordingApi
from hassette.types.enums import FailureKind

if TYPE_CHECKING:
    from hassette import Hassette
    from hassette.events import HassStateDict

LOGGER = getLogger(__name__)
EPOCH_TIMESTAMP = "1970-01-01T00:00:00+00:00"
UNRAISED_LABEL = "failures no harness call raised"
"""Teardown-failure label for the exit backstop's read of the app's runtime failures."""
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
        """
        self._app_cls = app_cls
        self._config_dict = dict(config)
        self._tmp_path = tmp_path
        self._store_seed = dict(store or {})

        # Set during __aenter__
        self._exit_stack: AsyncExitStack | None = None
        self._teardown_failures: list[tuple[str, BaseException]] = []
        self._shutdown_outcome: ShutdownOutcome | None = None
        self._harness: HassetteHarness | None = None
        self._app: AppType | None = None

        # Time control (set by freeze_time)
        self._test_clock = None
        self._time_patcher: list[object] | None = None
        self._time_patcher_registered: bool = False
        self._freeze_time_lock_held: bool = False

    async def __aenter__(self) -> "AppTestHarness[AppType]":
        """Set up the full harness with LIFO teardown via AsyncExitStack.

        A startup failure propagates as the original exception; each teardown step still runs, and its failures
        become notes on that exception.
        """
        exit_stack = AsyncExitStack()
        self._exit_stack = exit_stack
        self._teardown_failures = []
        self._shutdown_outcome = None

        try:
            await self._setup(exit_stack)
        except BaseException as exc:
            self._read_unraised_failures(exclude=exc)
            await self._close_exit_stack(None)
            self._note_teardown_failures(exc)
            raise

        return self

    async def _setup(self, exit_stack: AsyncExitStack) -> None:
        """Execute all setup steps, registering teardown callbacks as we go."""
        if self._tmp_path is not None:
            data_dir = self._tmp_path
        else:
            data_dir = Path(tempfile.mkdtemp(prefix="hassette_test_"))
            exit_stack.callback(self._cleanup_tmpdir, data_dir)

        hassette_config = make_test_config(data_dir=data_dir)

        app_config_cls = get_app_config_class(self._app_cls)

        # skip_global_set=True: the ContextVar is set below via context.use() so its reset is always registered.
        harness = (
            HassetteHarness(
                hassette_config,
                skip_global_set=True,
            )
            .with_bus()
            .with_scheduler()
            .with_state_proxy()
            .with_state_registry()
            .with_integration()
        )
        self._harness = harness

        # stop() is registered before start() so a start that fails
        # partway (e.g. a readiness timeout) still restores the task factory, timezone and
        # watchdog it already changed — stop() tolerates a partially started harness.
        exit_stack.push_async_callback(self._record_harness_stop, harness)
        await harness.start()

        # Set the global hassette ContextVar with context.use() so cleanup is always
        # registered unconditionally. set_global_hassette() returns None when the same
        # instance is already set (e.g., nested harnesses), which would silently skip token
        # cleanup and leave the next test with a stale ContextVar value. context.use()
        # always calls var.set() and registers var.reset(token) on exit, regardless of
        # whether the value was already present.
        exit_stack.enter_context(
            context.use(context.HASSETTE_INSTANCE, cast("Hassette", harness.hassette))  # pyright: ignore[reportArgumentType]
        )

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

        # Add app as child of hassette mock
        harness.hassette.children.append(app)
        app.parent = harness.hassette  # pyright: ignore[reportAttributeAccessIssue]

        self._app = app

        # Registered last so it unwinds first (LIFO): the app shuts down before harness.stop() runs.
        exit_stack.push_async_callback(self._record_app_shutdown, app)

        await wait_for_app_start(app)
        # The lifecycle commits an instance's declared entities once initialize() has finished (so after the app
        # resource reaches RUNNING, as here) and before the registry's RUNNING write, which the harness doesn't have.
        # The harness starts the app directly, so it commits here.
        await app.integration._commit_declarations()

    async def _record_app_shutdown(self, app: App) -> None:
        """Shut down the app, recording its teardown failures instead of raising them.

        The failures are the shutdown steps' reports (shutdown hooks, ``cleanup()`` closing the store, children), plus
        the exception when ``app.shutdown()`` itself raises. The outcome decides whether a clean exit fails (any
        result but ``DONE``); see ``_note_teardown_failures()`` and ``_raise_teardown_failures()``.
        """
        hassette = self.require_harness().hassette
        try:
            self._shutdown_outcome = await app.shutdown()
        except Exception as exc:
            LOGGER.warning("AppTestHarness: app.shutdown() raised during teardown", exc_info=True)
            self._shutdown_outcome = app.shutdown_outcome
            hassette.report_failure(app, exc, FailureKind.TEARDOWN, label=f"shutdown: {app.unique_name}")
        for report in hassette.take_failures(app, FailureKind.TEARDOWN):
            self._teardown_failures.append((report.label, report.exc))

    async def _record_harness_stop(self, harness: HassetteHarness) -> None:
        """Stop the ``HassetteHarness``, recording its teardown group instead of raising it."""
        try:
            await harness.stop()
        except Exception as exc:
            self._teardown_failures.append(("HassetteHarness.stop()", exc))

    def _read_unraised_failures(self, *, exclude: BaseException | None = None) -> None:
        """Record, as one teardown failure, the app's runtime failures that no harness call raised.

        This is the exit backstop: a failure the test's own work caused fails the test even when no ``simulate_*``
        call, drain or ``trigger_due_jobs()`` was there to raise it.

        Args:
            exclude: The exception already propagating, left out so its traceback isn't repeated in its own note.
        """
        if self._harness is None or self._app is None:
            return
        reports = self._harness.hassette.take_failures(self._app, FailureKind.RUNTIME)
        failure = failure_from_reports([r for r in reports if r.exc is not exclude])
        if failure is not None:
            self._teardown_failures.append((UNRAISED_LABEL, failure))

    async def _wait_and_read_unraised_failures(self) -> None:
        """Wait for the app's work to finish, then record the failures no harness call raised.

        The wait is the drain's, which raises those failures itself once the work is quiescent; either way they are
        recorded, not raised, so teardown still runs. A drain that doesn't reach quiescence is logged and the read
        goes ahead: a timer still pending at exit isn't a failure.

        Raises:
            BaseException: A non-``Exception`` failure (``pytest.fail()`` in a handler) or a cancellation, which
                ``__aexit__`` propagates as the exiting exception.
        """
        if self._harness is None or self._app is None:
            return
        try:
            await self.drain_task_bucket()
        except HandlerError as exc:
            self._teardown_failures.append((UNRAISED_LABEL, exc))
            return
        except DrainTimeout:
            LOGGER.warning("AppTestHarness: the app's work was still running at exit", exc_info=True)
        self._read_unraised_failures()

    async def _close_exit_stack(self, exc: BaseException | None) -> None:
        """Unwind the exit stack, passing it ``exc``. A failure it raises carries the teardown failures as notes."""
        exit_stack = self._exit_stack
        self._exit_stack = None
        if exit_stack is None:
            return
        try:
            if exc is None:
                await exit_stack.aclose()
            else:
                await exit_stack.__aexit__(type(exc), exc, exc.__traceback__)
        except BaseException as stack_exc:
            if stack_exc is not exc:
                self._note_teardown_failures(stack_exc)
            raise

    @property
    def _shutdown_failed(self) -> bool:
        """Whether the app's shutdown finished with any result but ``DONE``."""
        outcome = self._shutdown_outcome
        return outcome is not None and outcome.result is not ShutdownResult.DONE

    def _note_teardown_failures(self, exc: BaseException) -> None:
        """Attach each teardown failure, and a failed shutdown outcome, to the exception already propagating."""
        outcome = self._shutdown_outcome
        if outcome is not None and self._shutdown_failed:
            exc.add_note(f"AppTestHarness: app shutdown {outcome.result.name} ({outcome.reason})")
        for label, failure in self._teardown_failures:
            exc.add_note(format_failure_note(f"during teardown, {label}", failure))
        self._teardown_failures = []

    def _raise_teardown_failures(self) -> None:
        """On a clean exit, raise the teardown failures as one group, if any step failed.

        A shutdown outcome other than ``DONE`` fails the exit; its result and reason go in the group's message. The
        members are the reported original exceptions, or a summary built from the outcome when there are none.
        """
        failures = [failure for _label, failure in self._teardown_failures]
        self._teardown_failures = []
        outcome = self._shutdown_outcome
        if not failures and not self._shutdown_failed:
            return
        message = "errors during AppTestHarness teardown"
        if outcome is not None and self._shutdown_failed:
            message += f": {outcome.result.name} ({outcome.reason})"
            if not failures:
                failures.append(RuntimeError(f"app shutdown {outcome.result.name}: {outcome.reason}"))
        raise BaseExceptionGroup(message, failures)

    def _cleanup_tmpdir(self, data_dir: Path) -> None:
        """Remove auto-created tmpdir on teardown."""
        try:
            shutil.rmtree(data_dir, ignore_errors=True)
        except Exception as exc:
            LOGGER.warning("Failed to clean up tmpdir %s: %s", data_dir, exc)

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        """Tear down in LIFO order, surfacing every failure without replacing the test's own exception.

        On a clean exit, the app's work is drained first and any failure no harness call raised, a failed app
        shutdown, or a failing ``HassetteHarness.stop()`` raises as one ``BaseExceptionGroup`` (an
        ``ExceptionGroup`` unless a member isn't an ``Exception``). When the body raised, or the exit drain raised
        a non-``Exception`` failure or was cancelled, every step still runs, and each failure becomes a note on that
        exception.
        """
        if self._exit_stack is None:
            return
        if exc is not None:
            self._read_unraised_failures(exclude=exc)
            await self._close_exit_stack(exc)
            self._note_teardown_failures(exc)
            return
        try:
            await self._wait_and_read_unraised_failures()
        except BaseException as exit_exc:
            await self._close_exit_stack(exit_exc)
            self._note_teardown_failures(exit_exc)
            raise
        await self._close_exit_stack(None)
        self._raise_teardown_failures()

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
        (1970-01-01T00:00:00Z) for ``last_updated``. ``StateProxy`` only accepts a
        state-change event whose ``last_updated`` is newer than the cached one, so the
        epoch timestamp lets any later ``simulate_state_change`` for the same entity
        replace the seeded state.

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


async def wait_for_app_start(app: App) -> None:
    """Await the app's initialization attempt, raising its own exception when it fails.

    Raises:
        Exception: The exception initialization raised, with a note naming the app.
        TimeoutError: Initialization didn't finish within ``Timeouts.WAIT_FOR_READY``.
        asyncio.CancelledError: The initialization attempt was cancelled.
    """
    init_task = start(app)
    # None only when start() redispatches from another thread; the harness always starts on the loop thread.
    assert init_task is not None, "start() redispatched: AppTestHarness must enter on the event loop thread"
    done, _pending = await asyncio.wait([init_task], timeout=Timeouts.WAIT_FOR_READY)
    if not done:
        # The init task is left running: the app shutdown registered before this call cancels it during teardown.
        raise TimeoutError(
            f"AppTestHarness: {app.app_key} did not finish initializing within {Timeouts.WAIT_FOR_READY}s "
            f"(status: {app.status})"
        )
    try:
        init_task.result()
    except Exception as exc:
        exc.add_note(f"AppTestHarness: {app.app_key} failed during on_initialize")
        raise
