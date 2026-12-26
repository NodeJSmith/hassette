"""Unit tests for TelemetryRepository listener/job registration, status marking, and upsert."""

import time
from dataclasses import replace

import aiosqlite
import pytest
from hassette_wire import ScheduleStatus, ScheduleStatusReason

from hassette.core.database.telemetry.repository import (
    TelemetryRepository,
)
from hassette.core.registration import ScheduledJobRegistration
from tests.support.factories import DEFAULT_TEST_APP_KEY, make_job_registration, make_listener_registration
from tests.support.registration_rows import register_job_row, register_listener_row

from .conftest import (
    ONCE_LISTENER_NAME,
    fetch_job_field,
    fetch_listener_field,
)


async def test_register_listener_inserts_and_returns_id(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """register_listener() inserts a row and returns a valid positive integer ID."""
    reg = make_listener_registration()
    listener_id = await register_listener_row(telemetry_repo, reg)

    assert isinstance(listener_id, int)
    assert listener_id > 0

    app_key = await fetch_listener_field(telemetry_db, listener_id, "app_key")
    topic = await fetch_listener_field(telemetry_db, listener_id, "topic")
    assert app_key == DEFAULT_TEST_APP_KEY
    assert topic == "hass.event.state_changed"


async def test_register_job_inserts_and_returns_id(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """register_job() inserts a row and returns a valid positive integer ID."""
    reg = make_job_registration()
    job_id = await register_job_row(telemetry_repo, reg)

    assert isinstance(job_id, int)
    assert job_id > 0

    app_key = await fetch_job_field(telemetry_db, job_id, "app_key")
    job_name = await fetch_job_field(telemetry_db, job_id, "job_name")
    assert app_key == DEFAULT_TEST_APP_KEY
    assert job_name == "test_job"


async def test_register_job_persists_group(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """register_job() writes the group value to the database."""
    reg = make_job_registration(job_name="morning_job", group="morning")
    job_id = await register_job_row(telemetry_repo, reg)

    group = await fetch_job_field(telemetry_db, job_id, "group")
    assert group == "morning", f"Expected group='morning', got {group!r}"


async def test_register_job_persists_null_group(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """register_job() persists NULL for group when group is not set."""
    reg = make_job_registration()
    job_id = await register_job_row(telemetry_repo, reg)

    group = await fetch_job_field(telemetry_db, job_id, "group")
    assert group is None, f"Expected group=None, got {group!r}"


def make_timed_job_registration(
    next_run: float | None, fire_at: float | None, jitter: float | None
) -> ScheduledJobRegistration:
    """Return the "timed_job" registration carrying the given timing values."""
    return replace(make_job_registration(job_name="timed_job"), next_run=next_run, fire_at=fire_at, jitter=jitter)


async def fetch_job_timing(db: aiosqlite.Connection, job_id: int) -> tuple[object, object, object]:
    """Return the (next_run, fire_at, jitter) columns of a scheduled_jobs row."""
    return (
        await fetch_job_field(db, job_id, "next_run"),
        await fetch_job_field(db, job_id, "fire_at"),
        await fetch_job_field(db, job_id, "jitter"),
    )


async def test_register_job_persists_timing(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """register_job() writes next_run, fire_at, and jitter to the row."""
    job_id = await register_job_row(telemetry_repo, make_timed_job_registration(1_000.0, 1_004.5, 10.0))

    assert await fetch_job_timing(telemetry_db, job_id) == (1_000.0, 1_004.5, 10.0)


async def test_register_job_reregistration_overwrites_timing(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """Re-registering a job overwrites its timing columns, including back to NULL."""
    job_id = await register_job_row(telemetry_repo, make_timed_job_registration(1_000.0, 1_004.5, 10.0))

    same_id = await register_job_row(telemetry_repo, make_timed_job_registration(2_000.0, 2_000.0, None))
    assert same_id == job_id
    assert await fetch_job_timing(telemetry_db, job_id) == (2_000.0, 2_000.0, None)

    await register_job_row(telemetry_repo, make_timed_job_registration(None, None, None))
    assert await fetch_job_timing(telemetry_db, job_id) == (None, None, None)


async def test_mark_job_removed_sets_removed_at(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """mark_job_removed() sets removed_at to the current epoch time."""
    reg = make_job_registration(job_name="removable_job")
    job_id = await register_job_row(telemetry_repo, reg)

    removed_at = await fetch_job_field(telemetry_db, job_id, "removed_at")
    assert removed_at is None, "removed_at should be NULL before removal"

    before_ts = time.time()
    await telemetry_repo.mark_job_removed(job_id)
    after_ts = time.time()

    removed_at = await fetch_job_field(telemetry_db, job_id, "removed_at")
    assert removed_at is not None, "removed_at should be set after mark_job_removed()"
    assert before_ts <= removed_at <= after_ts, f"removed_at={removed_at} should be between {before_ts} and {after_ts}"


async def test_mark_job_status_updates_status_and_reason(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """mark_job_status() writes schedule_status and schedule_status_reason to the row."""
    reg = make_job_registration(job_name="status_job")
    job_id = await register_job_row(telemetry_repo, reg)

    await telemetry_repo.mark_job_status(job_id, ScheduleStatus.WAITING, None, next_run=None, fire_at=None, jitter=None)

    schedule_status = await fetch_job_field(telemetry_db, job_id, "schedule_status")
    schedule_status_reason = await fetch_job_field(telemetry_db, job_id, "schedule_status_reason")
    assert schedule_status == "waiting"
    assert schedule_status_reason is None

    await telemetry_repo.mark_job_status(
        job_id, ScheduleStatus.COMPLETED, ScheduleStatusReason.TRIGGER_ERROR, next_run=None, fire_at=None, jitter=None
    )

    schedule_status = await fetch_job_field(telemetry_db, job_id, "schedule_status")
    schedule_status_reason = await fetch_job_field(telemetry_db, job_id, "schedule_status_reason")
    assert schedule_status == "completed"
    assert schedule_status_reason == "trigger_error", (
        f"Expected schedule_status_reason='trigger_error', got {schedule_status_reason!r}"
    )


async def test_mark_job_status_writes_next_occurrence_timing(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """A SCHEDULED mark_job_status() replaces the registration timing with the next occurrence's."""
    job_id = await register_job_row(telemetry_repo, make_timed_job_registration(1_000.0, 1_004.5, 10.0))
    assert await fetch_job_timing(telemetry_db, job_id) == (1_000.0, 1_004.5, 10.0)

    await telemetry_repo.mark_job_status(
        job_id, ScheduleStatus.SCHEDULED, None, next_run=2_000.0, fire_at=2_007.25, jitter=10.0
    )

    assert await fetch_job_timing(telemetry_db, job_id) == (2_000.0, 2_007.25, 10.0)


@pytest.mark.parametrize("status", [ScheduleStatus.COMPLETED, ScheduleStatus.WAITING])
async def test_mark_job_status_terminal_transition_clears_timing(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
    status: ScheduleStatus,
) -> None:
    """A non-SCHEDULED mark_job_status() writes NULL to all three timing columns."""
    job_id = await register_job_row(telemetry_repo, make_timed_job_registration(1_000.0, 1_004.5, 10.0))

    await telemetry_repo.mark_job_status(job_id, status, None, next_run=None, fire_at=None, jitter=None)

    assert await fetch_job_timing(telemetry_db, job_id) == (None, None, None)
    assert await fetch_job_field(telemetry_db, job_id, "schedule_status") == status


async def test_clear_stale_job_timing_clears_only_rows_outside_live_ids(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """clear_stale_job_timing() NULLs the timing of a non-live row and leaves a live row's timing intact."""
    live_id = await register_job_row(telemetry_repo, make_timed_job_registration(1_000.0, 1_004.5, 10.0))
    stale_reg = replace(make_job_registration(job_name="stale_job"), next_run=500.0, fire_at=502.0, jitter=5.0)
    stale_id = await register_job_row(telemetry_repo, stale_reg)

    await telemetry_repo.clear_stale_job_timing([live_id])

    assert await fetch_job_timing(telemetry_db, live_id) == (1_000.0, 1_004.5, 10.0)
    assert await fetch_job_timing(telemetry_db, stale_id) == (None, None, None)


async def test_clear_stale_job_timing_with_no_live_ids_clears_every_row(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """An empty live list clears timing on every scheduled_jobs row."""
    job_id = await register_job_row(telemetry_repo, make_timed_job_registration(1_000.0, 1_004.5, 10.0))

    await telemetry_repo.clear_stale_job_timing([])

    assert await fetch_job_timing(telemetry_db, job_id) == (None, None, None)


async def test_mark_listener_cancelled_sets_removed_at(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """mark_listener_cancelled() sets removed_at to the current epoch time."""
    reg = make_listener_registration()
    listener_id = await register_listener_row(telemetry_repo, reg)

    removed_at = await fetch_listener_field(telemetry_db, listener_id, "removed_at")
    assert removed_at is None, "removed_at should be NULL before removal"

    before_ts = time.time()
    await telemetry_repo.mark_listener_cancelled(listener_id)
    after_ts = time.time()

    removed_at = await fetch_listener_field(telemetry_db, listener_id, "removed_at")
    assert removed_at is not None, "removed_at should be set after mark_listener_cancelled()"
    assert before_ts <= removed_at <= after_ts


async def test_register_listener_clears_removed_at_on_reregistration(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """Re-registering under the same natural key clears removed_at and preserves the row id."""
    reg = make_listener_registration()
    listener_id = await register_listener_row(telemetry_repo, reg)

    await telemetry_repo.mark_listener_cancelled(listener_id)

    removed_at = await fetch_listener_field(telemetry_db, listener_id, "removed_at")
    assert removed_at is not None, "removed_at should be set after mark_listener_cancelled()"

    new_id = await register_listener_row(telemetry_repo, reg)
    assert new_id == listener_id, "Re-registration must preserve the row id"

    removed_at = await fetch_listener_field(telemetry_db, listener_id, "removed_at")
    assert removed_at is None, "removed_at should be cleared to NULL after re-registration"


async def test_upsert_same_natural_key_returns_same_id(
    telemetry_repo: TelemetryRepository,
) -> None:
    """register_listener() with same natural key returns the same ID (upsert)."""
    reg = make_listener_registration()
    id_a = await register_listener_row(telemetry_repo, reg)
    id_b = await register_listener_row(telemetry_repo, reg)
    assert id_a == id_b


async def test_upsert_different_natural_key_returns_new_id(
    telemetry_repo: TelemetryRepository,
) -> None:
    """register_listener() with different topic returns a new ID."""
    id_a = await register_listener_row(
        telemetry_repo, make_listener_registration(topic="topic.a", name="test_app.on_a")
    )
    id_b = await register_listener_row(
        telemetry_repo, make_listener_registration(topic="topic.b", name="test_app.on_b")
    )
    assert id_a != id_b


async def test_upsert_updates_mutable_fields(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """Upsert updates debounce (mutable field) on conflict."""
    reg = make_listener_registration()
    listener_id = await register_listener_row(telemetry_repo, reg)

    updated_reg = make_listener_registration(debounce=5.0)
    new_id = await register_listener_row(telemetry_repo, updated_reg)
    assert new_id == listener_id

    debounce = await fetch_listener_field(telemetry_db, listener_id, "debounce")
    assert debounce == 5.0


async def test_once_true_upserts_by_name_topic(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """once=True listeners with a name upsert on (name, topic) like once=False listeners."""
    # Two registrations with same name+topic — should upsert to same row
    once_reg = make_listener_registration(once=True, name=ONCE_LISTENER_NAME)
    id_a = await register_listener_row(telemetry_repo, once_reg)
    id_b = await register_listener_row(telemetry_repo, once_reg)
    assert id_a == id_b

    cursor = await telemetry_db.execute("SELECT COUNT(*) AS count FROM listeners WHERE name = ?", (ONCE_LISTENER_NAME,))
    row = await cursor.fetchone()
    assert row is not None
    assert row["count"] == 1, "Upsert should produce a single row, not two inserts"


async def test_upsert_updates_human_description(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """Re-registering a listener refreshes human_description on the same row."""
    reg = make_listener_registration(human_description="entity light.kitchen")
    listener_id = await register_listener_row(telemetry_repo, reg)

    reg2 = make_listener_registration(human_description="entity light.kitchen -> off")
    new_id = await register_listener_row(telemetry_repo, reg2)
    assert new_id == listener_id

    human_description = await fetch_listener_field(telemetry_db, listener_id, "human_description")
    assert human_description == "entity light.kitchen -> off"


async def test_upsert_with_name_overrides_key(
    telemetry_repo: TelemetryRepository,
) -> None:
    """Two listeners with same handler+topic but different name= get different IDs."""
    reg_a = make_listener_registration(name="listener_a")
    reg_b = make_listener_registration(name="listener_b")
    id_a = await register_listener_row(telemetry_repo, reg_a)
    id_b = await register_listener_row(telemetry_repo, reg_b)
    assert id_a != id_b
