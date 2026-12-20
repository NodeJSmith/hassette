import asyncio
import importlib
import inspect
import json
import pkgutil
import socket
import textwrap
from collections.abc import Callable, Coroutine, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from io import StringIO
from logging import WARNING, Logger, getLogger
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, Any, NamedTuple
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite
import anyio
import pytest
import tomli_w
from hassette_wire import BackpressurePolicy, ExecutionMode, ResourceStatus

from hassette import context
from hassette.bus.delivery import Delivery
from hassette.bus.invoker import HandlerInvoker
from hassette.bus.listeners import EntityWatch, Listener, ListenerIdentity, ListenerOptions
from hassette.clock import Clock
from hassette.config.checks import APP_ENTRY_KEYS
from hassette.config.classes import AppManifest
from hassette.core.core import Hassette
from hassette.core.pipeline_counters import PipelineCounters
from hassette.core.registration import ListenerRegistration, ScheduledJobRegistration
from hassette.core.registration_ids import RegistrationIds
from hassette.core.telemetry.repository import TelemetryRepository
from hassette.events import RawStateChangeEvent
from hassette.events.hassette import HassetteFileWatcherEvent
from hassette.execution_mode import run_through_guard
from hassette.testing import create_state_change_event, wait_for
from hassette.testing._factories import create_component_loaded_event as create_component_loaded_event
from hassette.testing._factories import create_hassette_message_event as create_hassette_message_event
from hassette.testing._factories import create_service_registered_event as create_service_registered_event
from hassette.testing.config import DEFAULT_TEST_INSTANCE_NAME, TEST_SOURCE_LOCATION
from hassette.types.enums import GuardOutcome, Topic
from hassette.utils.func_utils import callable_name, callable_short_name
from tests.support.factories import make_hassette_event

if TYPE_CHECKING:
    from collections.abc import Generator

    from hassette_wire import SourceTier

    from hassette.bus.bus import Bus
    from hassette.core.database_service import DatabaseService
    from hassette.events import AnyEvent, HassStateDict
    from hassette.execution_mode import ExecutionModeGuard
    from hassette.types.types import BusErrorHandlerType, HandlerType, Predicate


SETTLE_SECONDS = 0.05
"""Default settle window: seconds to let a stray extra handler call land before a negative assertion."""

APP_STATUS_WAIT_SECONDS = 3
"""Default real-clock budget for an app to reach an expected status after a file-change event.

Covers the full hot-reload pipeline — config reload, teardown of the outgoing instance, import
and bootstrap of the new one — so it needs headroom for a loaded CI runner. Shared by every
``emit_change_and_wait_for_app_status`` call so the budget lives in one place.
"""

SHORT_SHUTDOWN_TIMEOUT_SECONDS = 0.1
"""Short ``shutdown_timeout_seconds`` for tests that want a hanging hook cut off at its bound quickly."""

DB_HASSETTE_TELEMETRY_WRITE_QUEUE_MAX = 500
"""``make_mock_hassette`` database queue-max override — smaller than the production default (1000) for test speed."""

DB_HASSETTE_DATABASE_MAX_SIZE_MB = 0
"""``make_mock_hassette`` database size-limit override — 0 disables the size failsafe."""

SIZE_FAILSAFE_TRIGGER_MB = 0.0001
"""Tiny max_size_mb guaranteed to trigger the size failsafe on any non-empty DB."""

DB_HASSETTE_SHUTDOWN_TIMEOUT_SECONDS = 5
"""``make_mock_hassette`` lifecycle override — shorter than the production default (10s) for test speed."""

GENEROUS_SHUTDOWN_TIMEOUT_SECONDS = 5.0
"""``shutdown_timeout_seconds`` for tests where a shutdown deadline, not the per-hook timeout, must be what
ends a hook."""

HANG_GUARD_TIMEOUT_SECONDS = 10.0
"""Real-clock ``wait_for`` budget that only turns a genuine hang into a failure (no assertion weight);
widened for xdist/CI jitter. Tests that assert a deadline should use their own short budget instead."""

SHORT_TASK_CANCEL_TIMEOUT_SECONDS = 0.1
"""Short ``task_cancellation_timeout_seconds`` for tests that need the TaskBucket cancel stage
to resolve quickly."""

EXIT_TASK_SURVIVOR_ERROR = "Exiting without waiting for tasks still running"
"""Text of the ERROR `hassette run`'s exit check logs before its task-survivor hard exit (`server.exit_after_run`)."""

EXIT_WATCHDOG_ERROR = "Hassette did not finish exiting in time"
"""Text of the ERROR the exit watchdog logs before its hard exit (``server.start_exit_watchdog``)."""

_FAILED_AUTH_LOGGER = "hassette.web.middleware"
"""Logger name `FailedAuthTracker`'s coalesced WARN is emitted on, shared by every failed-auth
WARN-capture helper below."""

STATE_CHANGED_TOPIC = str(Topic.HASS_EVENT_STATE_CHANGED)
"""String form of the state_changed HASS event topic, shared by every ``entity_topic()`` call below."""


class FakeStateReader:
    """Minimal dict-backed implementation of the StateReader protocol.

    Holds states keyed by entity_id and answers the two members StateReader
    declares: get_state, yield_domain_states.
    """

    def __init__(self, states: "dict[str, HassStateDict]") -> None:
        self.states = states

    def get_state(self, entity_id: str) -> "HassStateDict | None":
        return self.states.get(entity_id)

    def yield_domain_states(self, domain: str) -> "Generator[tuple[str, HassStateDict], Any, None]":
        for eid, state in self.states.items():
            if eid.startswith(f"{domain}."):
                yield eid, state


class UnprintableError(Exception):
    """An exception whose ``__str__`` raises, for paths that must record a failure without rendering it."""

    def __str__(self) -> str:
        raise ValueError("cannot render")


def noop() -> None:
    """Sync no-op — default handler for create_listener() and scheduler job tests."""


async def async_noop() -> None:
    """Async no-op — call it to get a coroutine object (e.g. bucket.spawn(async_noop()))."""


async def block_until_cancelled(self: Any) -> None:  # noqa: ARG001 - named to match Service.serve
    """Service.serve() body: blocks until the task is cancelled.

    Assign as ``serve = block_until_cancelled`` on a test Service subclass — the function
    is bound as an instance method via the normal descriptor protocol.
    """
    await asyncio.Event().wait()


async def registration_ids_for(repo: TelemetryRepository) -> RegistrationIds:
    """A ``RegistrationIds`` loaded from ``repo``'s database, as ``CommandExecutor`` loads it at startup."""
    ids = RegistrationIds(PipelineCounters())
    await ids.load(repo._db_service.db)
    return ids


async def register_listener_row(repo: TelemetryRepository, registration: ListenerRegistration) -> int:
    """Upsert ``registration``'s ``listeners`` row under the id production would give it, and return that id."""
    row_id = (await registration_ids_for(repo)).row_id_for_listener(registration)
    await repo.register_listener(registration, row_id)
    return row_id


async def register_job_row(repo: TelemetryRepository, registration: ScheduledJobRegistration) -> int:
    """Upsert ``registration``'s ``scheduled_jobs`` row under the id production would give it, and return that id."""
    row_id = (await registration_ids_for(repo)).row_id_for_job(registration)
    await repo.register_job(registration, row_id)
    return row_id


async def drain_db_writes(database_service: "DatabaseService") -> None:
    """Wait until every ``hassette.db`` write queued so far has run.

    Registration queues its row write and returns, so a test that reads a ``listeners`` or
    ``scheduled_jobs`` row right after registering calls this first. The write queue is FIFO,
    so an awaited no-op submitted now finishes only after every earlier write.
    """
    await database_service.submit(async_noop())


async def settle(seconds: float = SETTLE_SECONDS) -> None:
    """Give a stray extra handler call time to land before a negative assertion."""
    # negative-assertion: no event-driven alternative
    await asyncio.sleep(seconds)


def create_attr_change_event(
    old_attr_value: Any,
    new_attr_value: Any,
    *,
    attr_name: str = "brightness",
    entity_id: str = "light.office",
    old_value: str = "on",
    new_value: str = "on",
) -> RawStateChangeEvent:
    """Create a state-change event where a single attribute changes and the state itself doesn't.

    Collapses the dominant shape used across attribute-predicate tests (AttrFrom/AttrTo/
    AttrDidChange/AttrComparison/DidChange-with-attr-source): the entity's state stays "on",
    and only one attribute (brightness by default) moves from ``old_attr_value`` to
    ``new_attr_value``. Override ``entity_id``/``old_value``/``new_value`` for the handful of
    cases that vary the base state as well.
    """
    return create_state_change_event(
        entity_id=entity_id,
        old_value=old_value,
        new_value=new_value,
        old_attrs={attr_name: old_attr_value},
        new_attrs={attr_name: new_attr_value},
    )


def create_app_manifest(
    suffix: str,
    app_dir: Path,
    enabled: bool = True,
    app_config: dict | list[dict] | None = None,
) -> AppManifest:
    """Create an AppManifest; each instance is named the app key (``<key>_<index>`` for a list) unless set."""
    key = f"my_app_{suffix}"
    if isinstance(app_config, list):
        app_config = [{"instance_name": f"{key}_{i}", **cfg} for i, cfg in enumerate(app_config)]
    else:
        app_config = {"instance_name": key, **(app_config or {})}

    filename = f"my_app_{suffix}.py"
    class_name = f"MyApp{suffix.capitalize()}"
    full_path = app_dir / filename

    return AppManifest(
        app_key=key,
        filename=filename,
        class_name=class_name,
        enabled=enabled,
        app_config=app_config,
        app_dir=app_dir,
        full_path=full_path,
    )


def get_app_manifest_for_toml(app: AppManifest) -> dict[str, Any]:
    """Convert an AppManifest to an app table: its set fields that an app entry accepts, with ``config``."""
    data = app.model_dump(exclude_unset=True)
    config = data.pop("app_config", data.pop("config", {}))
    entry = {key: value for key, value in data.items() if key in APP_ENTRY_KEYS}
    return {**entry, "config": config}


def write_app_toml(
    toml_file: Path,
    *,
    app_dir: Path,
    dev_mode: bool = True,
    apps: list[AppManifest] | None = None,
    only_apps: tuple[str, ...] = (),
) -> None:
    """Write a hassette.toml with specified apps, and `only_apps` (the file form of ``hassette run --app``) if given."""
    apps = apps or []

    apps_section: dict[str, Any] = {"directory": app_dir.as_posix()}
    for app in apps:
        apps_section[app.app_key] = get_app_manifest_for_toml(app)

    hassette_dict: dict[str, Any] = {
        "dev_mode": dev_mode,
        "apps": apps_section,
    }
    if only_apps:
        hassette_dict["only_apps"] = list(only_apps)

    toml_dict = {"hassette": hassette_dict}

    # Convert any non-serializable types to strings for TOML compatibility
    toml_dict = json.loads(json.dumps(toml_dict, indent=2, default=str))

    with toml_file.open("wb") as f:
        tomli_w.dump(toml_dict, f)


def write_app(app_dir: Path, filename: str, source: str) -> Path:
    """Write `source` as a module inside `app_dir`, creating the directory if needed.

    For app files whose exact source matters (the unconfigured-app scan, import behavior). Use
    `write_test_app_with_decorator` instead when a canned App subclass is enough.
    """
    app_dir.mkdir(parents=True, exist_ok=True)
    path = app_dir / filename
    path.write_text(textwrap.dedent(source))
    return path


def write_test_app_with_decorator(
    app_file: Path,
    class_name: str,
    config_fields: dict | None = None,
) -> None:
    """Write a test app Python file."""
    getLogger(__name__).debug("Writing test app to %s", app_file)
    config_fields_str = ""

    if config_fields:
        for field_name, field_type in config_fields.items():
            config_fields_str += f"\n    {field_name}: {field_type} = None"

    content = f'''
from hassette import App, AppConfig

class {class_name}Config(AppConfig):
    """Config for {class_name}."""{config_fields_str}

class {class_name}(App[{class_name}Config]):
    """Test app."""

    async def on_initialize(self) -> None:
        self.logger.info("{class_name} initialized")
'''

    app_file.write_text(textwrap.dedent(content).lstrip())


async def emit_file_change_event(hassette: "Hassette", changed_paths: set[Path]) -> None:
    """Emit a synthetic file-watcher event for the given paths."""
    event = HassetteFileWatcherEvent.from_paths(changed_file_paths=changed_paths)
    await hassette.send_event(event)


async def wire_up_app_state_listener(
    bus: "Bus",
    event: asyncio.Event,
    app_key: str,
    status: ResourceStatus,
) -> None:
    """Wire up a listener that fires when a specific app reaches the given status."""

    async def handler() -> None:
        bus.task_bucket.post_to_loop(event.set)

    bus.on_app_state_changed(
        handler=handler,
        app_key=app_key,
        status=status,
        once=True,
        name=f"tests.support.wire_up_{app_key}_{status}",
        # Once-listeners participate in collision tracking, so re-wiring the same
        # (app_key, status) — e.g. across a hot-reload — would raise without replace.
        if_exists="replace",
    )


async def emit_change_and_wait_for_app_status(
    hassette: "Hassette",
    changed_paths: set[Path],
    *app_keys: str,
    status: ResourceStatus = ResourceStatus.RUNNING,
    timeout: float = APP_STATUS_WAIT_SECONDS,
) -> None:
    """Emit a synthetic file-change event and wait for each named app to reach ``status``.

    The arrange-and-await half of a hot-reload test. Listeners are wired before the event is
    emitted so a fast reload cannot fire before anything is listening, and all apps are awaited
    under a single deadline.

    Write the config or app-file changes before calling — this only announces them. ``status``
    covers the non-RUNNING waits, e.g. ``ResourceStatus.STOPPED`` after an app is disabled.
    Repeated ``app_keys`` are deduplicated, preserving order.
    """
    reached_events: list[asyncio.Event] = []
    # Listeners are named per (app_key, status) and registered with if_exists="replace", so a
    # repeated app_key would orphan the earlier event and hang until the deadline. Dedupe,
    # preserving order.
    for app_key in dict.fromkeys(app_keys):
        reached = asyncio.Event()
        await wire_up_app_state_listener(hassette.bus, reached, app_key, status)
        reached_events.append(reached)

    await emit_file_change_event(hassette, changed_paths)

    with anyio.fail_after(timeout):
        for reached_event in reached_events:
            await reached_event.wait()


def make_task_bucket() -> MagicMock:
    """Create a MagicMock TaskBucket suitable for Listener construction in tests.

    ``spawn`` creates a real ``asyncio.Task`` when a loop is running so the execution-mode
    guard (which spawns and awaits the cancellable child handler task) behaves like production.
    Outside a running loop it returns a MagicMock so sync-context construction still works.

    ``pending_task_names()`` defaults to an empty tuple (not an unconfigured, truthy
    ``MagicMock``) so callers that check it for shutdown evidence (e.g. the Resource shutdown
    stages in ``hassette.resources.base``) see "nothing pending" by default, matching a real,
    freshly constructed ``TaskBucket``. ``cancel_all()`` defaults to an ``AsyncMock`` returning
    the same empty tuple, mirroring the real ``TaskBucket.cancel_all()`` return shape, and
    ``cancellable_tasks()`` to an empty list. ``shutdown_stage_finished`` is ``False`` (the owner is
    running); a truthy ``MagicMock`` there would make the bus and scheduler skip every invocation.
    """
    tb = MagicMock()
    tb.make_async_adapter = MagicMock(side_effect=lambda fn: fn)
    tb.pending_task_names = MagicMock(return_value=())
    tb.cancel_all = AsyncMock(return_value=())
    tb.cancellable_tasks = MagicMock(return_value=[])
    tb.shutdown_stage_finished = False

    def spawn_side_effect(coro: Any, *, name: str | None = None) -> Any:  # noqa: ARG001
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            # No loop (sync-context test): close the coroutine so it isn't reported as
            # "never awaited", then hand back a MagicMock standing in for the Task.
            if asyncio.iscoroutine(coro):
                coro.close()
            return MagicMock()
        return asyncio.create_task(coro)

    tb.spawn = MagicMock(side_effect=spawn_side_effect)
    return tb


def make_stopped_task_bucket() -> MagicMock:
    """A ``make_task_bucket()`` whose owner has stopped: ``shutdown_stage_finished`` is ``True``."""
    bucket = make_task_bucket()
    bucket.shutdown_stage_finished = True
    return bucket


class ControlledClock:
    """Mutable clock for deterministic `RateLimiter` throttle tests.

    Defaults to starting at 1.0, but a zero-origin clock (`start=0.0`) works too —
    `RateLimiter` tracks "no prior call" with `_throttle_last_time = None`, not `0.0`, so
    a monotonic clock that legitimately returns `0.0` on its first call still fires.
    Callable directly as a `RateLimiter(clock=...)` argument.
    """

    def __init__(self, start: float = 1.0) -> None:
        self.time = start

    def __call__(self) -> float:
        return self.time

    def advance_to(self, value: float) -> None:
        self.time = value


def make_controlled_clock(start: float = 1.0) -> ControlledClock:
    """Create a `ControlledClock` starting at `start` for injecting into `RateLimiter(clock=...)`."""
    return ControlledClock(start)


def make_addrinfo(ip: str) -> tuple[Any, ...]:
    """Build one ``socket.getaddrinfo``-shaped result tuple for ``ip``.

    Shared by ``trusted_proxies`` hostname-resolution tests (``tests/unit/web/test_auth.py``,
    ``tests/integration/web_api/test_auth.py``, ``tests/unit/core/test_web_api_service.py``) that
    patch the event loop's resolver (see :func:`patch_loop_getaddrinfo`) and need a fixed-shape
    stdlib stand-in for its return value — ``loop.getaddrinfo`` returns the identical tuple shape
    as ``socket.getaddrinfo``.
    """
    if ":" in ip:
        return (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, 0, 0, 0))
    return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))


def patch_loop_getaddrinfo(
    *, return_value: list[tuple[Any, ...]] | None = None, side_effect: BaseException | None = None
) -> AbstractContextManager[AsyncMock]:
    """Patch the running event loop's DNS resolver for ``trusted_proxies`` hostname-resolution tests.

    ``hassette.web.auth.trusted_proxies._resolve_hostname`` resolves hostnames via
    ``asyncio.get_running_loop().getaddrinfo(...)`` (bounded by an explicit timeout) rather than
    calling the blocking ``socket.getaddrinfo`` directly, so tests must patch
    ``asyncio.BaseEventLoop.getaddrinfo`` — the coroutine method looked up on whatever concrete
    loop class is running — with an async replacement, not the synchronous stdlib call. Shared by
    ``tests/unit/web/test_auth_trusted_proxies.py``, ``tests/integration/web_api/test_auth.py``,
    and ``tests/unit/core/test_web_api_service.py``.

    Pass exactly one of ``return_value`` (a list of :func:`make_addrinfo`-shaped tuples, the
    success case) or ``side_effect`` (an exception instance to raise, e.g.
    ``socket.gaierror("no such host")``, the failure case).
    """
    if side_effect is not None:
        return patch("asyncio.BaseEventLoop.getaddrinfo", new_callable=AsyncMock, side_effect=side_effect)
    return patch("asyncio.BaseEventLoop.getaddrinfo", new_callable=AsyncMock, return_value=return_value)


async def seed_listener_for_fk(
    db: aiosqlite.Connection,
    *,
    app_key: str = "test.App",
    name: str = "test_listener",
    handler_method: str = "on_event",
    topic: str = "state_changed",
) -> None:
    """Insert a minimal listener row and commit, for tests needing a valid FK target.

    ``name`` is NOT NULL in the unified schema, so any test writing to a table with a
    listener_id foreign key needs a real listener row to reference.
    """
    await db.execute(
        "INSERT INTO listeners (app_key, name, handler_method, topic, source_location) VALUES (?, ?, ?, ?, ?)",
        (app_key, name, handler_method, topic, TEST_SOURCE_LOCATION),
    )
    await db.commit()


def create_listener(
    handler: "HandlerType" = noop,
    *,
    topic: str = "state_changed.light.test",
    owner_id: str = "test_owner",
    task_bucket: Any = None,
    where: "Predicate | Sequence[Predicate] | None" = None,
    scope: "Sequence[Predicate]" = (),
    kwargs: Mapping[str, Any] | None = None,
    once: bool = False,
    debounce: float | None = None,
    throttle: float | None = None,
    timeout: float | None = None,
    timeout_disabled: bool = False,
    mode: "ExecutionMode | str" = ExecutionMode.PARALLEL,
    backpressure: "BackpressurePolicy | str" = BackpressurePolicy.BLOCK,
    app_key: str = "",
    name: str | None = None,
    source_tier: "SourceTier" = "app",
    immediate: bool = False,
    duration: float | None = None,
    entity_id: str | None = None,
    attribute: str | None = None,
    hold_predicate: "Predicate | None" = None,
    error_handler: "BusErrorHandlerType | None" = None,
    app_error_handler_resolver: "Callable[[], BusErrorHandlerType | None] | None" = None,
    source_location: str = "",
    registration_source: str = "",
    logger: Logger | None = None,
    clock: Callable[[], float] | None = None,
) -> Listener:
    """Test factory: build a Listener from simple kwargs.

    Constructs sub-structs internally and delegates to Listener.create().
    Default handler is a sync no-op (`noop`); default task_bucket is a MagicMock.

    Args:
        clock: Zero-arg callable returning the current monotonic time, forwarded to the
            RateLimiter built for debounce/throttle. Defaults to ``time.monotonic`` when
            None. Use to inject a controlled clock for deterministic throttle tests.
        scope: Registration-built selection filters (as ``Bus`` builds them), evaluated before ``where``.
    """
    # duration + debounce/throttle incompatibility is validated by Listener.create() below.
    if duration is not None and not entity_id:
        raise ValueError("'duration' requires an entity_id — use on_state_change() or on_attribute_change()")
    if immediate and not entity_id:
        raise ValueError("'immediate' requires an entity_id — use on_state_change() or on_attribute_change()")

    if task_bucket is None:
        task_bucket = make_task_bucket()

    handler_name = callable_name(handler)
    short_name = callable_short_name(handler)

    identity = ListenerIdentity(
        owner_id=owner_id,
        app_key=app_key,
        instance_name=DEFAULT_TEST_INSTANCE_NAME,
        name=name,
        source_tier=source_tier,
        handler_name=handler_name,
        handler_short_name=short_name,
        source_location=source_location,
        registration_source=registration_source,
    )

    options = ListenerOptions(
        once=once,
        debounce=debounce,
        throttle=throttle,
        timeout=timeout,
        timeout_disabled=timeout_disabled,
        mode=ExecutionMode(mode),
        backpressure=BackpressurePolicy(backpressure),
    )

    invoker = HandlerInvoker.create(
        task_bucket=task_bucket,
        handler=handler,
        kwargs=kwargs,
        options=options,
        error_handler=error_handler,
        app_error_handler_resolver=app_error_handler_resolver,
        clock=clock,
    )

    entity_watch: EntityWatch | None = None
    if entity_id:
        # EntityWatch carries entity_id even when duration/immediate are None —
        # BusService uses entity_id for cancel-listener topic construction and state reads.
        entity_watch = EntityWatch(
            entity_id=entity_id,
            duration=duration,
            immediate=immediate,
            attribute=attribute,
            hold_predicate=hold_predicate,
        )

    return Listener.create(
        topic=topic,
        identity=identity,
        options=options,
        invoker=invoker,
        where=where,
        entity_watch=entity_watch,
        scope=scope,
        logger=logger or getLogger("test"),
    )


def make_delivery(
    listener: Listener | None = None, event: "AnyEvent | None" = None, *, is_synthetic: bool = False
) -> Delivery:
    """Test factory: a ``Delivery`` of ``event`` to ``listener`` on the listener's own topic.

    Defaults to ``create_listener()`` and a fresh ``make_hassette_event()``.
    """
    listener = listener if listener is not None else create_listener()
    event = event if event is not None else make_hassette_event()
    return Delivery(listener, event, listener.topic, is_synthetic=is_synthetic)


async def cleanup_hassette_streams(instance: Hassette) -> None:
    """Close the event streams in test teardown; the close is idempotent and a no-op on unopened streams."""
    await instance.event_stream_service.close_streams()


def fill_event_channel(instance: Hassette) -> None:
    """Queue events until the event channel's buffer is full, without waiting for a receiver."""
    send_stream, _ = instance.event_stream_service.require_open_streams()  # no public non-blocking send
    while True:
        try:
            send_stream.send_nowait(make_hassette_event())
        except anyio.WouldBlock:
            return


def last_json_record(stream: StringIO) -> dict[str, Any]:
    """Parse the most recent JSON log record written to a test log stream.

    Args:
        stream: Stream that a JSON-rendering log handler wrote to.

    Returns:
        The last non-blank line of the stream, parsed as a dict.
    """
    lines = [line for line in stream.getvalue().strip().splitlines() if line.strip()]
    assert lines, "no log records were emitted to the stream"
    return json.loads(lines[-1])


def first_json_record_containing(stream: StringIO, text: str) -> dict[str, Any]:
    """Parse the first JSON log record in a test log stream whose raw line contains `text`.

    Args:
        stream: Stream that a JSON-rendering log handler wrote to.
        text: Substring identifying the record of interest, usually its message.

    Returns:
        The first matching line, parsed as a dict.
    """
    lines = [line for line in stream.getvalue().strip().splitlines() if text in line]
    assert lines, f"no log record containing {text!r} was emitted to the stream"
    return json.loads(lines[0])


@contextmanager
def capture_failed_auth_warn(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Capture WARN records from the failed-auth middleware logger for the wrapped block.

    Shared by `tests/unit/web/test_middleware.py` (drives `FailedAuthTracker` directly) and
    `tests/integration/web_api/test_auth.py` (drives it indirectly through real requests) so
    both keep exactly one copy of the logger name being captured.
    """
    with caplog.at_level(WARNING, logger=_FAILED_AUTH_LOGGER):
        yield


def entity_topic(entity_id: str) -> str:
    """Build the state_changed bus topic for a specific entity, e.g. for `Bus.wait_for()` calls."""
    return f"{STATE_CHANGED_TOPIC}.{entity_id}"


def assert_failed_auth_warn_count(caplog: pytest.LogCaptureFixture, expected: int) -> None:
    """Assert the number of coalesced 'failed auth attempts' WARN records captured so far.

    Centralizes the message substring so a reword of the WARN in
    `src/hassette/web/middleware.py` can't silently make every call site match zero records.
    """
    warn_records = [r for r in caplog.records if "failed auth attempts" in r.getMessage()]
    assert len(warn_records) == expected, (
        f"expected {expected} 'failed auth attempts' WARN record(s), got {len(warn_records)}: {warn_records!r}"
    )


class PrimedGuard(NamedTuple):
    """Result of :func:`prime_guard` — the artifacts a test needs after the guard is primed."""

    gate: asyncio.Event
    """Release this to let the running invocation complete."""

    running_task: asyncio.Task[GuardOutcome]
    """The task that is blocked on ``gate``."""

    queued_task: asyncio.Task[GuardOutcome] | None
    """The task parked in ``guard.pending``, or ``None`` when no queued call was requested."""


async def prime_guard(
    guard: "ExecutionModeGuard",
    spawn: Callable[..., "asyncio.Task[None]"],
    pending_done: "set[asyncio.Future[None]]",
    *,
    invoke_queued: Callable[[], Coroutine[Any, Any, None]] | None = None,
    owner_running: Callable[[], bool] = lambda: True,
    hang_guard_timeout: float = 10.0,
) -> PrimedGuard:
    """Start one running invocation through the guard, optionally park a queued one behind it.

    The running invocation blocks on an internal ``gate`` event so the guard stays busy.
    When ``invoke_queued`` is provided, a second ``run_through_guard`` call is started and
    this helper waits deterministically for it to appear in ``guard.pending`` before
    returning — callers can assert on the queued state immediately.

    This helper does **not** fit tests that need a custom ``invoke_running`` body (e.g.
    stall-watch threshold tests) or tests that need to observe the moment *before* the
    running invocation starts. It is strictly for the "prime the guard so I can test what
    happens next" arrange step.

    Args:
        guard: The execution-mode guard to prime.
        spawn: Task-spawning callable (``make_spawn()`` or a caller-supplied variant).
        pending_done: The shared pending-done future set passed to ``run_through_guard``.
        invoke_queued: If given, the body for a second, queued invocation that parks behind
            the running one. If ``None``, only the running invocation is started.
        owner_running: Passed to both ``run_through_guard`` calls; flip what it returns to stop the owner.
        hang_guard_timeout: Maximum seconds to wait for deterministic handshake events.
            Generous default covers CI scheduling jitter.

    Returns:
        A :class:`PrimedGuard` with the gate, the running task, and (when requested) the
        queued task.
    """
    gate = asyncio.Event()
    started = asyncio.Event()

    async def invoke_running() -> None:
        started.set()
        await gate.wait()

    running_task = asyncio.create_task(
        run_through_guard(
            guard, spawn, pending_done, invoke_running, MagicMock(), "r", lambda: None, owner_running=owner_running
        )
    )
    await asyncio.wait_for(started.wait(), timeout=hang_guard_timeout)

    queued_task: asyncio.Task[GuardOutcome] | None = None
    if invoke_queued is not None:
        queued_task = asyncio.create_task(
            run_through_guard(
                guard, spawn, pending_done, invoke_queued, MagicMock(), "q", lambda: None, owner_running=owner_running
            )
        )
        await wait_for(lambda: len(guard.pending) >= 1, timeout=hang_guard_timeout)

    return PrimedGuard(gate=gate, running_task=running_task, queued_task=queued_task)


def exception_classes_defined_in(package: ModuleType) -> set[type[BaseException]]:
    """Every public exception or warning class defined in *package*'s public submodules, re-exported or not.

    Walks the submodules rather than the package namespace, so a class someone forgot to import into
    ``__init__.py`` still shows up. Private (``_``-prefixed) submodules hold internal machinery, not public classes.
    """
    found: set[type[BaseException]] = set()
    for info in pkgutil.iter_modules(package.__path__):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{package.__name__}.{info.name}")
        found.update(
            cls
            for name, cls in inspect.getmembers(module, inspect.isclass)
            if issubclass(cls, BaseException) and cls.__module__ == module.__name__ and not name.startswith("_")
        )
    return found


@contextmanager
def use_instance_clock(clock: Clock) -> Iterator[None]:
    """Put a stand-in ``Hassette`` instance whose only attribute is ``clock`` in context.

    For unit tests of code that resolves the clock or timezone through ``hassette.utils.date_utils`` without a
    harness.
    """
    with context.use_hassette(lambda: SimpleNamespace(clock=clock)):  # pyright: ignore[reportArgumentType]
        yield
