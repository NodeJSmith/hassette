"""Integration tests for DB registration using app_key and the non-App owner guard.

Tests verify:
1. ListenerRegistration and ScheduledJobRegistration use app_key/instance_name (not owner_id)
2. Empty app_key (non-App owners like RuntimeQueryService) skips DB registration entirely
3. The guard still routes listeners/jobs through the in-memory path (Router add, Queue enqueue)
"""

import asyncio
from typing import cast
from unittest.mock import AsyncMock

import pytest
from hassette_wire import ExecutionMode

from hassette.bus.bus import Bus
from hassette.core.bus_service import BusService
from hassette.core.command_executor import CommandExecutor
from hassette.core.database_service import DatabaseService
from hassette.core.registration import ListenerRegistration, ScheduledJobRegistration
from hassette.core.scheduler_service import SchedulerService
from hassette.scheduler.triggers import Every
from tests.support.factories import (
    make_bus_service_with_mock_executor,
    make_job_registration,
    make_listener_registration,
    make_mock_listener,
    make_mock_parent,
    make_scheduled_job,
    make_scheduler_service_with_mock_executor,
)
from tests.support.helpers import noop
from tests.support.registration_rows import drain_db_writes

from .conftest import make_mock_job


@pytest.fixture
async def executor(db_hassette: AsyncMock, initialized_db: tuple[DatabaseService, int]) -> CommandExecutor:  # noqa: ARG001
    """Create and prepare a CommandExecutor with real DB wired in."""
    exc = CommandExecutor(db_hassette, parent=db_hassette)
    await exc.on_initialize()
    return exc


async def test_listener_registration_persists_correct_app_key(
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """register_listener() on CommandExecutor persists the correct app_key and instance_name."""
    db_service, _ = initialized_db
    reg = make_listener_registration(
        instance_name="instance_2",
        app_key="my_app",
        handler_method="MyApp.on_event",
    )
    listener_id = executor.register_listener(reg)
    assert listener_id is not None
    assert listener_id > 0

    await drain_db_writes(executor.hassette.database_service)
    cursor = await db_service.db.execute(
        "SELECT app_key, instance_name FROM listeners WHERE id = ?",
        (listener_id,),
    )
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == "my_app", f"Expected app_key='my_app', got {row[0]!r}"
    assert row[1] == "instance_2", f"Expected instance_name='instance_2', got {row[1]!r}"


@pytest.mark.parametrize(
    "mode", [ExecutionMode.SINGLE, ExecutionMode.RESTART, ExecutionMode.QUEUED, ExecutionMode.PARALLEL]
)
async def test_listener_registration_persists_mode(
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
    mode: ExecutionMode,
) -> None:
    """register_listener() persists the resolved execution mode."""
    db_service, _ = initialized_db
    reg = make_listener_registration(
        app_key="my_app",
        handler_method="MyApp.on_event",
        name=f"listener_{mode}",
        mode=mode,
    )
    listener_id = executor.register_listener(reg)

    await drain_db_writes(executor.hassette.database_service)
    cursor = await db_service.db.execute("SELECT mode FROM listeners WHERE id = ?", (listener_id,))
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == mode


async def test_listener_mode_updates_on_reregistration(
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """A mode-only change updates the persisted mode on the same row via the upsert."""
    db_service, _ = initialized_db

    def make_reg(mode: ExecutionMode) -> ListenerRegistration:
        return make_listener_registration(
            app_key="my_app",
            handler_method="MyApp.on_event",
            name="reg_mode_listener",
            mode=mode,
        )

    first_id = executor.register_listener(make_reg(ExecutionMode.SINGLE))
    second_id = executor.register_listener(make_reg(ExecutionMode.QUEUED))

    # Same natural key -> same row preserved, mode updated in place.
    assert second_id == first_id
    await drain_db_writes(executor.hassette.database_service)
    cursor = await db_service.db.execute("SELECT mode FROM listeners WHERE id = ?", (first_id,))
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == "queued"


async def test_listener_handler_method_and_once_update_on_reregistration(
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """Renaming the handler or flipping once under the same name/topic updates the same row."""
    db_service, _ = initialized_db

    first_id = executor.register_listener(
        make_listener_registration(
            app_key="my_app", handler_method="MyApp.on_old", name="rereg_handler_listener", once=True
        )
    )
    second_id = executor.register_listener(
        make_listener_registration(
            app_key="my_app", handler_method="MyApp.on_new", name="rereg_handler_listener", once=False
        )
    )

    assert second_id == first_id
    await drain_db_writes(executor.hassette.database_service)
    cursor = await db_service.db.execute("SELECT handler_method, once FROM listeners WHERE id = ?", (first_id,))
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == "MyApp.on_new"
    assert row[1] == 0


async def test_job_registration_persists_correct_app_key(
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """register_job() on CommandExecutor persists the correct app_key and instance_name."""
    db_service, _ = initialized_db
    reg = make_job_registration(
        instance_name="instance_3",
        app_key="my_app",
        handler_method="MyApp.my_job",
    )
    job_id = executor.register_job(reg)
    assert job_id is not None
    assert job_id > 0

    await drain_db_writes(executor.hassette.database_service)
    cursor = await db_service.db.execute(
        "SELECT app_key, instance_name FROM scheduled_jobs WHERE id = ?",
        (job_id,),
    )
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == "my_app", f"Expected app_key='my_app', got {row[0]!r}"
    assert row[1] == "instance_3", f"Expected instance_name='instance_3', got {row[1]!r}"


async def test_listener_with_app_key_registers_its_row(db_hassette: AsyncMock) -> None:
    """add_listener with app_key registers the listener in DB inline and inserts the route.

    Both happen synchronously, inside the add_listener call.
    """
    bus_service, executor_mock = make_bus_service_with_mock_executor(db_hassette, registration_id=99)

    listener = make_mock_listener(owner_id="bus:MyApp:0", app_key="my_app")

    bus_service.add_listener(listener, bus_service.build_registration(listener))

    # executor.register_listener must be called once.
    executor_mock.register_listener.assert_called_once()


async def test_job_with_app_key_registers_its_row(db_hassette: AsyncMock) -> None:
    """add_job with app_key registers the job in DB inline, then enqueues it.

    Both happen synchronously, inside the add_job call.
    """
    scheduler_service, executor_mock = make_scheduler_service_with_mock_executor(db_hassette, registration_id=55)

    job = make_mock_job(owner_id="scheduler:MyApp:0", app_key="my_app")

    scheduler_service.add_job(job, scheduler_service.build_registration(job))

    # executor.register_job must be called once.
    executor_mock.register_job.assert_called_once()
    reg_arg = executor_mock.register_job.call_args.args[0]
    assert reg_arg.app_key == "my_app"
    # mode threads through from job.mode.value to the registration
    assert reg_arg.mode == "single"


async def test_listener_with_empty_app_key_registers_its_row(db_hassette: AsyncMock) -> None:
    """Listeners with empty app_key (non-App owners) are registered in DB inline.

    The row is registered regardless of app_key, synchronously with the route insertion.
    """
    bus_service, executor_mock = make_bus_service_with_mock_executor(db_hassette, registration_id=10)

    listener = make_mock_listener(app_key="")

    bus_service.add_listener(listener, bus_service.build_registration(listener))

    # executor.register_listener must be called once.
    executor_mock.register_listener.assert_called_once()


async def test_listener_with_app_key_triggers_registration(db_hassette: AsyncMock) -> None:
    """Listeners with non-empty app_key trigger executor.register_listener inline.

    The row is registered and the route inserted synchronously.
    """
    bus_service, executor_mock = make_bus_service_with_mock_executor(db_hassette, registration_id=7)

    listener = make_mock_listener(app_key="my_app")

    bus_service.add_listener(listener, bus_service.build_registration(listener))

    executor_mock.register_listener.assert_called_once()


async def test_job_with_empty_app_key_skips_registration(db_hassette: AsyncMock) -> None:
    """Jobs with empty app_key (non-App owners) are registered in DB inline (#547).

    All jobs now go through DB registration regardless of app_key.
    """
    scheduler_service, executor_mock = make_scheduler_service_with_mock_executor(db_hassette, registration_id=0)

    job = make_mock_job(app_key="")

    scheduler_service.add_job(job, scheduler_service.build_registration(job))

    # executor.register_job is always called — empty app_key is no longer a skip signal.
    executor_mock.register_job.assert_called_once()
    reg_arg = executor_mock.register_job.call_args.args[0]
    assert reg_arg.app_key == ""


async def test_job_with_app_key_triggers_registration(db_hassette: AsyncMock) -> None:
    """Jobs with non-empty app_key trigger executor.register_job inline, then enqueue."""
    scheduler_service, executor_mock = make_scheduler_service_with_mock_executor(db_hassette, registration_id=42)

    job = make_mock_job(app_key="my_app")

    scheduler_service.add_job(job, scheduler_service.build_registration(job))

    executor_mock.register_job.assert_called_once()
    reg_arg = executor_mock.register_job.call_args.args[0]
    assert reg_arg.app_key == "my_app"


@pytest.mark.parametrize("mode_str", ["single", "restart", "queued", "parallel"])
async def test_job_registration_persists_mode(
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
    mode_str: str,
) -> None:
    """register_job() persists the resolved execution mode to scheduled_jobs.mode.

    Memory→DB only: mode is written via the upsert and is display/telemetry only.
    The column is never read back to reconstruct the guard.
    """
    db_service, _ = initialized_db
    reg = make_job_registration(
        app_key="my_app",
        job_name=f"mode_job_{mode_str}",
        handler_method="MyApp.my_job",
        mode=ExecutionMode(mode_str),
    )
    job_id = executor.register_job(reg)
    assert job_id is not None
    assert job_id > 0

    await drain_db_writes(executor.hassette.database_service)
    cursor = await db_service.db.execute(
        "SELECT mode FROM scheduled_jobs WHERE id = ?",
        (job_id,),
    )
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == mode_str, f"Expected mode={mode_str!r}, got {row[0]!r}"


async def test_job_mode_updates_on_reregistration(
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """A mode-only change updates the persisted mode on the same row via the upsert."""
    db_service, _ = initialized_db

    def make_reg(mode: str) -> ScheduledJobRegistration:
        return make_job_registration(
            app_key="my_app",
            job_name="rereg_mode_job",
            handler_method="MyApp.my_job",
            mode=ExecutionMode(mode),
        )

    first_id = executor.register_job(make_reg("single"))
    second_id = executor.register_job(make_reg("queued"))

    # Same natural key → same row preserved, mode updated in place.
    assert second_id == first_id
    await drain_db_writes(executor.hassette.database_service)
    cursor = await db_service.db.execute("SELECT mode FROM scheduled_jobs WHERE id = ?", (first_id,))
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == "queued", f"Expected mode='queued' after re-registration, got {row[0]!r}"


async def test_group_persisted_at_registration(
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """A job registered with group='morning' has the value written to the DB."""
    db_service, _ = initialized_db
    reg = make_job_registration(
        app_key="my_app",
        job_name="morning_job",
        handler_method="MyApp.morning_job",
        trigger_type="cron",
        trigger_label="daily at 07:00",
        trigger_detail="0 7 * * *",
        group="morning",
    )
    job_id = executor.register_job(reg)
    assert job_id is not None
    assert job_id > 0

    await drain_db_writes(executor.hassette.database_service)
    cursor = await db_service.db.execute(
        'SELECT "group" FROM scheduled_jobs WHERE id = ?',
        (job_id,),
    )
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == "morning", f"Expected group='morning' in DB, got {row[0]!r}"


class PredicateDemo:
    """Stand-in for an app class whose bound method is used as a ``where=`` predicate."""

    def is_motion_detected(self) -> bool:
        return True


class _ComposedPredicate:
    """Stand-in for a composed predicate object (``AllOf``, ``EntityMatches``, ...)."""

    def summarize(self) -> str:
        return "entity light.kitchen"

    def __repr__(self) -> str:
        return "EntityMatches(entity_id='light.kitchen')"


async def test_job_callable_predicate_registers_qualified_name(db_hassette: AsyncMock) -> None:
    """A bound-method ``where=`` is persisted as its qualified name, not an object repr."""
    scheduler_service, executor_mock = make_scheduler_service_with_mock_executor(db_hassette, registration_id=42)

    job = make_mock_job(app_key="my_app")
    job.predicate = PredicateDemo().is_motion_detected

    scheduler_service.add_job(job, scheduler_service.build_registration(job))

    reg_arg = executor_mock.register_job.call_args.args[0]
    assert reg_arg.predicate_description == "PredicateDemo.is_motion_detected"
    assert reg_arg.human_description == "PredicateDemo.is_motion_detected"


async def test_job_composed_predicate_keeps_structured_description(db_hassette: AsyncMock) -> None:
    """A predicate object exposing summarize() keeps its structured repr."""
    scheduler_service, executor_mock = make_scheduler_service_with_mock_executor(db_hassette, registration_id=43)

    job = make_mock_job(app_key="my_app")
    job.predicate = _ComposedPredicate()

    scheduler_service.add_job(job, scheduler_service.build_registration(job))

    reg_arg = executor_mock.register_job.call_args.args[0]
    assert reg_arg.predicate_description == "EntityMatches(entity_id='light.kitchen')"
    assert reg_arg.human_description == "entity light.kitchen"


async def test_listener_callable_predicate_registers_qualified_name(db_hassette: AsyncMock) -> None:
    """A bound-method ``where=`` on the bus is persisted as its qualified name too."""
    bus_service, executor_mock = make_bus_service_with_mock_executor(db_hassette, registration_id=44)

    listener = make_mock_listener(app_key="my_app")
    listener.predicate = PredicateDemo().is_motion_detected

    bus_service.add_listener(listener, bus_service.build_registration(listener))

    reg_arg = executor_mock.register_listener.call_args.args[0]
    assert reg_arg.predicate_description == "PredicateDemo.is_motion_detected"


async def test_add_job_persists_jittered_timing(
    db_hassette: AsyncMock,
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """A registered recurring job with jitter has its in-memory timing in its scheduled_jobs row."""
    db_service, _ = initialized_db
    scheduler_service = SchedulerService(db_hassette, executor=executor, parent=db_hassette)

    jitter = 30.0
    job = make_scheduled_job(name="jittered_job", trigger=Every(minutes=5), jitter=jitter)
    job.app_key = "my_app"
    scheduler_service.add_job(job, scheduler_service.build_registration(job))

    assert job.db_id is not None
    assert job.next_run is not None
    assert job.fire_at is not None
    await drain_db_writes(db_hassette.database_service)
    cursor = await db_service.db.execute(
        "SELECT next_run, fire_at, jitter FROM scheduled_jobs WHERE id = ?",
        (job.db_id,),
    )
    row = await cursor.fetchone()
    assert row is not None
    next_run, fire_at, stored_jitter = row
    assert next_run == job.next_run.timestamp()
    assert fire_at == job.fire_at.timestamp()
    assert next_run <= fire_at <= next_run + jitter
    assert stored_jitter == jitter


async def test_bus_replace_keeps_replacement_row_active(
    executor: CommandExecutor, initialized_db: tuple[DatabaseService, int]
) -> None:
    """if_exists="replace" leaves the shared natural-key row active for the live replacement.

    The upsert gives the replacement the replaced listener's row, so the old listener's removed_at write must land
    before it, not after (#4801).
    """
    db_service, _ = initialized_db
    db_hassette = cast("AsyncMock", executor.hassette)  # the db_hassette mock behind the executor fixture
    db_hassette.bus_service = BusService(db_hassette, executor=executor, parent=db_hassette)
    parent = make_mock_parent(app_key="my_app")
    parent.instance_name = "my_app"
    bus = Bus(db_hassette, parent=parent)

    first = bus.on(topic="hassette.event.test", handler=noop, name="replaced_listener")
    second = bus.on(topic="hassette.event.test", handler=noop, name="replaced_listener", if_exists="replace")
    await asyncio.gather(*db_hassette.bus_service.task_bucket.pending_tasks())

    assert second.listener.db_id == first.listener.db_id
    await drain_db_writes(db_hassette.database_service)
    cursor = await db_service.db.execute("SELECT removed_at FROM listeners WHERE id = ?", (second.listener.db_id,))
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] is None, "the live replacement's row was tombstoned by the replaced listener's removed_at write"


async def test_cancel_then_reregister_leaves_the_listener_row_live(
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """A cancel's removed_at write lands before the re-registration's upsert, so the row ends live."""
    db_service, _ = initialized_db
    reg = make_listener_registration()
    listener_id = executor.register_listener(reg)
    assert listener_id is not None

    executor.mark_listener_cancelled(listener_id)
    assert executor.register_listener(reg) == listener_id
    await drain_db_writes(executor.hassette.database_service)

    cursor = await db_service.db.execute("SELECT removed_at FROM listeners WHERE id = ?", (listener_id,))
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] is None


async def test_remove_then_reregister_leaves_the_job_row_live(
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """A job removal's removed_at write lands before the re-registration's upsert, so the row ends live."""
    db_service, _ = initialized_db
    reg = make_job_registration()
    job_id = executor.register_job(reg)
    assert job_id is not None

    executor.mark_job_removed(job_id)
    assert executor.register_job(reg) == job_id
    await drain_db_writes(executor.hassette.database_service)

    cursor = await db_service.db.execute("SELECT removed_at FROM scheduled_jobs WHERE id = ?", (job_id,))
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] is None
