"""Shared fixtures for integration tests."""

import shutil
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from hassette_wire import ExecutionMode, SourceTier

from hassette import Hassette
from hassette import context as hassette_context
from hassette.commands import ExecuteJob, InvokeHandler
from hassette.config.config import HassetteConfig
from hassette.core.command_executor import CommandExecutor
from hassette.core.database_service import DatabaseService
from hassette.core.execution_record import ExecutionRecord
from hassette.core.state_proxy import StateProxy
from hassette.core.sync_executor import SyncExecutor
from hassette.state_manager import StateManager
from hassette.testing import make_sensor_state_dict
from tests.integration.app_factory_lifecycle_helpers import (
    app_factory,
    app_lifecycle,
    app_registry,
    failing_manifest,
    initialized_failing,
    multi_instance_manifest,
    running_multi_instance,
)
from tests.integration.state_proxy_helpers import build_state_proxy
from tests.support.harness import send_and_wait
from tests.support.helpers import (
    DB_HASSETTE_DATABASE_MAX_SIZE_MB,
    DB_HASSETTE_SHUTDOWN_TIMEOUT_SECONDS,
    DB_HASSETTE_TELEMETRY_WRITE_QUEUE_MAX,
    cleanup_hassette_streams,
)
from tests.support.mock_hassette import make_mock_hassette

# App factory/lifecycle fixtures shared by several modules: re-exported so pytest discovers them by name.
__all__ = [
    "app_factory",
    "app_lifecycle",
    "app_registry",
    "failing_manifest",
    "initialized_failing",
    "multi_instance_manifest",
    "running_multi_instance",
]

if TYPE_CHECKING:
    from hassette.testing import HassetteHarness
    from hassette.types.types import BusErrorHandlerType

_HARNESS_FIXTURES = frozenset(
    {
        "hassette_with_sync_executor",
        "hassette_with_bus",
        "hassette_with_scheduler",
        "hassette_with_file_watcher",
        "hassette_with_state_proxy",
        "hassette_with_state_registry",
        "hassette_with_app_handler",
        # hassette_with_mock_api excluded: yields (Api, SimpleTestServer), not HassetteHarness.
        # hassette_with_app_handler_custom_config excluded: function-scoped, recreated fresh per test.
    }
)


@pytest.fixture
async def hassette_instance(test_config: HassetteConfig) -> AsyncIterator[Hassette]:
    """A freshly built ``Hassette``, current for the test; its event streams are closed afterwards.

    A test that drives ``run_forever()`` opens the streams; the loop hooks it installs name no root, so nothing
    else needs restoring.
    """
    test_config.reload()
    with hassette_context.use_hassette(lambda: Hassette(test_config)) as instance:
        try:
            yield instance
        finally:
            await cleanup_hassette_streams(instance)


@pytest.fixture(autouse=True)
async def cleanup_harness(request: pytest.FixtureRequest) -> None:
    """Reset all active module-scoped harness components before each test.

    Function-scoped fixtures (hassette_with_app_handler_custom_config)
    are recreated fresh per test and don't need cleanup.
    """
    for name in _HARNESS_FIXTURES & set(request.fixturenames):
        harness: HassetteHarness = request.getfixturevalue(name)
        await harness.reset()


@pytest.fixture
def premigrated_db_path(_migrated_db_template: Path, tmp_path: Path) -> Path:
    """Copy the pre-migrated DB template into a fresh tmp_path for test isolation."""
    dst = tmp_path / "hassette.db"
    shutil.copy2(_migrated_db_template, dst)
    return dst


@pytest.fixture
def db_hassette(premigrated_db_path: Path, sync_executor: SyncExecutor) -> AsyncMock:
    """Provide a mock Hassette with real validated config pointing to a pre-migrated DB.

    Note: telemetry/conftest.py defines a variant with web_api={"run": True} for telemetry tests.
    """
    hassette = make_mock_hassette(
        data_dir=premigrated_db_path.parent,
        set_ready=False,
        sealed=False,
        database={
            "telemetry_write_queue_max": DB_HASSETTE_TELEMETRY_WRITE_QUEUE_MAX,
            "max_size_mb": DB_HASSETTE_DATABASE_MAX_SIZE_MB,
        },
        lifecycle={"shutdown_timeout_seconds": DB_HASSETTE_SHUTDOWN_TIMEOUT_SECONDS},
    )
    # _create_task_bucket reads hassette.sync_executor when wiring every Resource built
    # from this mock (CommandExecutor, BusService, SchedulerService) — wire the real
    # SyncExecutor so run_in_thread works instead of raising on a None executor.
    hassette.sync_executor = sync_executor
    return hassette


@pytest.fixture
async def initialized_db(db_hassette: AsyncMock) -> AsyncIterator[tuple[DatabaseService, int]]:
    """Initialize a real DatabaseService and create a session row.

    Yields:
        Tuple of (DatabaseService instance, session_id).
    """
    db_service = DatabaseService(db_hassette, parent=db_hassette)
    await db_service.on_initialize()
    try:
        now = time.time()
        cursor = await db_service.db.execute(
            "INSERT INTO sessions (started_at, last_heartbeat_at, status) VALUES (?, ?, 'running')",
            (now, now),
        )
        session_id = cursor.lastrowid
        assert session_id is not None
        db_hassette.session_id = session_id
        db_hassette.try_session_id.return_value = session_id
        await db_service.db.commit()
        db_hassette.database_service = db_service
        yield db_service, session_id
    finally:
        await db_service.on_shutdown()


@pytest.fixture
async def executor(
    db_hassette: AsyncMock, initialized_db: tuple[DatabaseService, int]
) -> AsyncIterator[CommandExecutor]:
    """Create and prepare a CommandExecutor with real DB wired in."""
    _db_service, _session_id = initialized_db
    exc = CommandExecutor(db_hassette, parent=db_hassette)
    await exc.on_initialize()
    try:
        yield exc
    finally:
        await exc.on_shutdown()


def invoke_cmd(
    listener: MagicMock,
    *,
    listener_id: int | None = 1,
    effective_timeout: float | None = None,
    topic: str = "test",
    source_tier: SourceTier = "app",
    event: MagicMock | None = None,
    app_level_error_handler: "BusErrorHandlerType | None" = None,
) -> InvokeHandler:
    """Build the InvokeHandler command the executor receives for a bus dispatch.

    ``event`` defaults to a fresh ``MagicMock()``.
    """
    return InvokeHandler(
        listener=listener,
        event=event if event is not None else MagicMock(),
        topic=topic,
        listener_id=listener_id,
        source_tier=source_tier,
        effective_timeout=effective_timeout,
        app_level_error_handler=app_level_error_handler,
    )


def pop_execution_record(executor: CommandExecutor) -> ExecutionRecord:
    """Pop the record ``executor`` queued for the execution that just ran.

    Asserts the queue is non-empty and the entry is an ``ExecutionRecord`` so callers can go
    straight to the field they care about.
    """
    assert not executor._write_queue.empty()
    record = executor._write_queue.get_nowait()
    assert isinstance(record, ExecutionRecord)
    return record


async def execute_job_and_pop_record(
    executor: CommandExecutor, job: Any, func: Callable[..., Any], *, job_db_id: int | None
) -> ExecutionRecord:
    """Execute an app-tier ``ExecuteJob`` for ``job`` and pop the ``kind="job"`` record it queued."""
    cmd = ExecuteJob(job=job, callable=func, job_db_id=job_db_id, source_tier="app", effective_timeout=None)
    await executor.execute(cmd)
    record = pop_execution_record(executor)
    assert record.kind == "job"
    return record


def pop_user_timeout_error_record(executor: CommandExecutor) -> ExecutionRecord:
    """Pop the queued record and assert it captured a user-raised ``TimeoutError`` as an error.

    A ``TimeoutError`` raised by user code is a plain error with a traceback, never the
    framework's ``timed_out`` status.
    """
    record = pop_execution_record(executor)
    assert record.status == "error"
    assert record.error_type == "TimeoutError"
    assert record.error_traceback is not None
    return record


def make_mock_job(
    *,
    owner_id: str = "test_owner",
    app_key: str = "my_app",
    name: str = "test_job",
    error_handler: Callable[..., Any] | None = None,
    db_id: int | None = None,
    mode: ExecutionMode = ExecutionMode.SINGLE,
) -> MagicMock:
    """Return a mock ScheduledJob with the union of fields needed across integration tests."""
    job = MagicMock()
    job.owner_id = owner_id
    job.app_key = app_key
    job.name = name
    job.job = MagicMock(__qualname__="MyApp.my_job")
    job.trigger = None
    job.args = ()
    job.kwargs = {}
    job.db_id = db_id
    job.mode = mode
    job.error_handler = error_handler
    job.group = None
    return job


def make_manifest_mock(
    app_key: str = "my_app",
    filename: str = "my_app.py",
    class_name: str = "MyApp",
    enabled: bool = True,
    autostart: bool = True,
    app_config: dict | list[dict] | None = None,
    app_dir: Path | None = None,
    full_path: Path | None = None,
) -> MagicMock:
    """Build a manifest mock for config/source endpoint tests."""
    m = MagicMock()
    m.app_key = app_key
    m.filename = filename
    m.class_name = class_name
    m.enabled = enabled
    m.autostart = autostart
    m.app_config = app_config if app_config is not None else {"instance_name": app_key}
    m.app_dir = app_dir or Path("/apps")
    m.full_path = full_path or (m.app_dir / filename)
    return m


@pytest.fixture
def state_manager(hassette_with_state_proxy: "HassetteHarness") -> StateManager:
    """A StateManager wired to the state-proxy harness."""
    return StateManager(hassette_with_state_proxy.hassette, parent=hassette_with_state_proxy.hassette)


@pytest.fixture
async def seeded_sensor_state_manager(
    hassette_with_state_proxy: "HassetteHarness", state_manager: StateManager
) -> StateManager:
    """The ``state_manager`` fixture after ``seed_multi_shape_sensors`` has populated the proxy."""
    await seed_multi_shape_sensors(hassette_with_state_proxy)
    return state_manager


async def seed_multi_shape_sensors(hassette: "HassetteHarness") -> None:
    """Seed a fixture spanning all four sensor shapes, an uptime sensor (maps to the timestamp
    shape), an unknown-shape sensor with no metadata, and a numeric-metadata sensor whose value
    fails conversion.
    """
    entities = {
        "sensor.temperature": make_sensor_state_dict(
            "sensor.temperature", "21.5", unit_of_measurement="°C", device_class="temperature"
        ),
        "sensor.mode": make_sensor_state_dict("sensor.mode", "cool", device_class="enum", options=["cool", "heat"]),
        "sensor.last_motion": make_sensor_state_dict(
            "sensor.last_motion", "2024-01-01T00:00:00+00:00", device_class="timestamp"
        ),
        "sensor.uptime": make_sensor_state_dict("sensor.uptime", "2024-01-01T00:00:00+00:00", device_class="uptime"),
        "sensor.expiry": make_sensor_state_dict("sensor.expiry", "2024-01-01", device_class="date"),
        "sensor.garbage": make_sensor_state_dict(
            "sensor.garbage", "not-a-number", unit_of_measurement="°C", device_class="temperature"
        ),
        "sensor.no_metadata": make_sensor_state_dict("sensor.no_metadata", "some text"),
    }
    for entity_id, state_dict in entities.items():
        await send_and_wait(hassette, entity_id, None, state_dict)


@pytest.fixture
async def state_proxy() -> AsyncIterator[StateProxy]:
    """A StateProxy on a mock hassette (``build_state_proxy``), initialized and shut down around the test."""
    proxy = build_state_proxy()
    await proxy.on_initialize()
    yield proxy
    await proxy.on_shutdown()
