"""TelemetryRepository: write SQL for registration, execution and other telemetry rows."""

import contextlib
import sqlite3
import time
from collections.abc import AsyncIterator
from logging import getLogger
from typing import TYPE_CHECKING, Any

import aiosqlite
from hassette_wire import ScheduleStatus, ScheduleStatusReason

from hassette.config.classes import AppManifest
from hassette.core.database.sql import SQL_BEGIN, LoggerOwner, safe_rollback
from hassette.core.database.telemetry.execution_queries import TRIGGER_COLUMNS
from hassette.core.database.telemetry.helpers import STORAGE_ERRORS
from hassette.core.database.telemetry.insert_params import (
    EXECUTION_INSERT_SQL,
    api_write_insert_params,
    blocking_event_insert_params,
    execution_insert_params,
    job_insert_params,
    lifecycle_event_insert_params,
    listener_insert_params,
    manifest_insert_params,
)
from hassette.core.database.telemetry.reconcile_sql import (
    build_clear_stale_job_timing_query,
    build_delete_stale_jobs_query,
    build_retire_query,
)
from hassette.core.execution_record import ExecutionRecord
from hassette.core.registration import ListenerRegistration, ScheduledJobRegistration
from hassette.schemas.log_models import BlockingEvent
from hassette.types.types import is_framework_key

if TYPE_CHECKING:
    from hassette_wire import ApiWriteOutcome

    from hassette.core.api_write_recorder import ApiWriteRow
    from hassette.core.database.service import DatabaseService
    from hassette.core.database.telemetry.lifecycle_rows import LifecycleChange
    from hassette.core.listener_miss_recorder import ListenerMissRow
    from hassette.core.registration_ids import RegistrationIds

LOGGER = getLogger(__name__)


_LISTENER_MISS_LAST_COLUMNS = ("last_ts", *TRIGGER_COLUMNS)
"""``listener_misses`` columns that describe the last dropped event, replaced together by a newer rollup."""

_LISTENER_MISS_COLUMNS = (
    "listener_id",
    "hour_ts",
    "reason",
    "filter",
    "count",
    "first_ts",
    *_LISTENER_MISS_LAST_COLUMNS,
)

_LISTENER_MISS_LAST_SET = ", ".join(
    f"{column} = CASE WHEN excluded.last_ts >= last_ts THEN excluded.{column} ELSE {column} END"
    for column in _LISTENER_MISS_LAST_COLUMNS
)

# INSERT ... SELECT so a row whose listener was deleted since it was recorded inserts nothing. The SELECT's
# WHERE also keeps SQLite from parsing ON CONFLICT as a join constraint. Every SET expression reads the stored
# row's old values, so replacing last_ts doesn't change the CASE tests that follow it.
_LISTENER_MISS_UPSERT_SQL = f"""
    INSERT INTO listener_misses ({", ".join(_LISTENER_MISS_COLUMNS)})
    SELECT {", ".join(f":{column}" for column in _LISTENER_MISS_COLUMNS)}
    WHERE EXISTS (SELECT 1 FROM listeners WHERE id = :listener_id)
    ON CONFLICT(listener_id, hour_ts, reason, filter) DO UPDATE SET
        count = count + excluded.count,
        first_ts = MIN(first_ts, excluded.first_ts),
        {_LISTENER_MISS_LAST_SET}
"""


class TelemetryRepository:
    """Holds the SQL that records telemetry rows.

    Covers listener and job registrations, executions, app manifests, blocking events, API writes, listener
    misses and lifecycle events. Log records, session bookkeeping (including its startup and shutdown cleanup)
    and retention deletes are written elsewhere.

    Holds a reference to ``DatabaseService`` and accesses ``db`` lazily inside
    each coroutine body — never at construction time or call sites — so that
    the repository is safe to instantiate before the database is ready.

    The coroutines run on the ``DatabaseService`` write queue. Callers pass them to ``submit()`` to await the
    write, or to ``enqueue()`` or ``enqueue_never_drop()`` for a fire-and-forget one.
    """

    def __init__(self, db_service: "DatabaseService") -> None:
        self._db_service = db_service

    async def register_listener(self, registration: ListenerRegistration, row_id: int) -> None:
        """Upsert a listener registration into the listeners table under ``row_id``.

        ``row_id`` comes from ``RegistrationIds``, which already holds the stored row's id for a known
        natural key, so the explicit id and the conflict target always agree. Uses
        ``INSERT ... ON CONFLICT DO UPDATE`` to preserve the row ID across restarts (FK preservation). The
        conflict target exactly matches the unique index
        ``idx_listeners_natural ON listeners(app_key, instance_name, name, topic)``.
        Mutable fields are updated on conflict; identity fields are left unchanged.
        ``retired_at`` is reset to NULL when a retired row is re-registered.

        Both once=True and once=False listeners participate in the same upsert path.
        The unique index covers all listeners; once=True listeners with a non-empty
        stable name can still benefit from ID preservation across restarts.

        Args:
            registration: The listener registration data.
            row_id: The row's id.
        """
        db = self._db_service.db

        await db.execute(
            """
            INSERT INTO listeners (
                id, app_key, instance_name, handler_method, topic,
                debounce, throttle, once,
                predicate_description, human_description,
                source_location, registration_source, name, source_tier,
                immediate, duration, entity_id, mode, backpressure
            ) VALUES (
                :id, :app_key, :instance_name, :handler_method, :topic,
                :debounce, :throttle, :once,
                :predicate_description, :human_description,
                :source_location, :registration_source, :name, :source_tier,
                :immediate, :duration, :entity_id, :mode, :backpressure
            )
            ON CONFLICT(app_key, instance_name, name, topic)
            DO UPDATE SET
                handler_method = excluded.handler_method,
                debounce = excluded.debounce,
                throttle = excluded.throttle,
                once = excluded.once,
                predicate_description = excluded.predicate_description,
                human_description = excluded.human_description,
                source_location = excluded.source_location,
                registration_source = excluded.registration_source,
                source_tier = excluded.source_tier,
                immediate = excluded.immediate,
                duration = excluded.duration,
                entity_id = excluded.entity_id,
                mode = excluded.mode,
                backpressure = excluded.backpressure,
                retired_at = NULL,
                removed_at = NULL  -- re-registration clears removal
            """,
            {**listener_insert_params(registration), "id": row_id},
        )
        await db.commit()

    async def register_job(self, registration: ScheduledJobRegistration, row_id: int) -> None:
        """Upsert a scheduled job registration into the scheduled_jobs table under ``row_id``.

        ``row_id`` comes from ``RegistrationIds``, as for ``register_listener``. Uses
        ``INSERT ... ON CONFLICT DO UPDATE`` to preserve the row ID across restarts (FK preservation).
        Mutable fields are updated on conflict;
        ``job_name`` (the natural key component) is left unchanged.
        ``retired_at`` is reset to NULL when a retired row is re-registered.

        The timing columns are overwritten on every registration, including back to NULL:
        ``next_run`` (unjittered next fire time, epoch seconds), ``fire_at`` (actual dispatch
        time after jitter, epoch seconds), and ``jitter`` (configured upper bound, seconds).
        Each is NULL when the job has no next occurrence or no jitter.

        Args:
            registration: The scheduled job registration data.
            row_id: The row's id.
        """
        db = self._db_service.db
        await db.execute(
            """
            INSERT INTO scheduled_jobs (
                id, app_key, instance_name, job_name, handler_method,
                trigger_type,
                trigger_label, trigger_detail,
                repeat,
                args_json, kwargs_json,
                source_location, registration_source, source_tier,
                "group", mode,
                predicate_description, human_description,
                schedule_status, schedule_status_reason,
                next_run, fire_at, jitter
            ) VALUES (
                :id, :app_key, :instance_name, :job_name, :handler_method,
                :trigger_type,
                :trigger_label, :trigger_detail,
                :repeat,
                :args_json, :kwargs_json,
                :source_location, :registration_source, :source_tier,
                :group, :mode,
                :predicate_description, :human_description,
                :schedule_status, :schedule_status_reason,
                :next_run, :fire_at, :jitter
            )
            ON CONFLICT(app_key, instance_name, job_name)
            DO UPDATE SET
                handler_method = excluded.handler_method,
                trigger_type = excluded.trigger_type,
                trigger_label = excluded.trigger_label,
                trigger_detail = excluded.trigger_detail,
                repeat = excluded.repeat,
                args_json = excluded.args_json,
                kwargs_json = excluded.kwargs_json,
                source_location = excluded.source_location,
                registration_source = excluded.registration_source,
                source_tier = excluded.source_tier,
                "group" = excluded."group",
                mode = excluded.mode,
                predicate_description = excluded.predicate_description,
                human_description = excluded.human_description,
                schedule_status = excluded.schedule_status,
                schedule_status_reason = excluded.schedule_status_reason,
                next_run = excluded.next_run,
                fire_at = excluded.fire_at,
                jitter = excluded.jitter,
                retired_at = NULL,
                removed_at = NULL  -- re-registration clears removal
            """,
            {**job_insert_params(registration), "id": row_id},
        )
        await db.commit()

    async def upsert_app_manifest(self, manifest: AppManifest) -> int:
        """Upsert an app manifest into the app_manifests table.

        Uses ``INSERT ... ON CONFLICT DO UPDATE`` keyed on ``app_key`` (simpler than the
        listener/job natural keys since manifests are per-app, not per-instance) to preserve
        the row ID across restarts. ``updated_at`` is explicitly set in the ``DO UPDATE SET``
        clause because the column ``DEFAULT`` expression only fires on INSERT, not on UPDATE.

        Args:
            manifest: The app manifest to persist.

        Returns:
            The row ID of the inserted (or matched) row.
        """
        db = self._db_service.db
        cursor = await db.execute(
            """
            INSERT INTO app_manifests (
                app_key, class_name, display_name, description, filename, enabled, autostart
            ) VALUES (
                :app_key, :class_name, :display_name, :description, :filename, :enabled, :autostart
            )
            ON CONFLICT(app_key)
            DO UPDATE SET
                class_name = excluded.class_name,
                display_name = excluded.display_name,
                description = excluded.description,
                filename = excluded.filename,
                enabled = excluded.enabled,
                autostart = excluded.autostart,
                updated_at = strftime('%Y-%m-%dT%H:%M:%f', 'now')  -- format must match migrations_sql/011.sql
            RETURNING id
            """,
            manifest_insert_params(manifest),
        )
        return await commit_returning_id(db, cursor)

    async def mark_job_removed(self, db_id: int) -> None:
        """Set ``removed_at`` to the current epoch time for the given job row.

        This is the write body ``CommandExecutor.mark_job_removed`` queues on the write queue when a job is
        removed, so that the durable ``removed`` state survives heap removal.

        Args:
            db_id: The ``id`` of the ``scheduled_jobs`` row to mark as removed.
        """
        db = self._db_service.db
        await db.execute(
            "UPDATE scheduled_jobs SET removed_at = :removed_at WHERE id = :id",
            {"removed_at": time.time(), "id": db_id},
        )
        await db.commit()

    async def mark_job_status(
        self,
        db_id: int,
        status: ScheduleStatus,
        reason: ScheduleStatusReason | None,
        *,
        next_run: float | None,
        fire_at: float | None,
        jitter: float | None,
    ) -> None:
        """Persist a ``Job.transition_to()`` status change and the job's timing for the given row.

        Called after every schedule-status transition (scheduled, waiting, completed) so a
        degraded (DB-only) response still reflects the job's true status and next occurrence
        when live enrichment is unavailable. The timing columns are written in the same
        UPDATE as the status, so a non-``SCHEDULED`` transition clears them by passing
        ``None``. Does not touch ``removed_at`` — that is a separate lifecycle axis handled
        by ``mark_job_removed``.

        Args:
            db_id: The ``id`` of the ``scheduled_jobs`` row to update.
            status: The new ``schedule_status``.
            reason: The new ``schedule_status_reason`` value, or ``None`` to clear it.
            next_run: Unjittered next fire time (epoch seconds), or ``None`` to clear it.
            fire_at: Actual dispatch time after jitter (epoch seconds), or ``None`` to clear it.
            jitter: Configured jitter upper bound (seconds), or ``None`` to clear it.
        """
        db = self._db_service.db
        await db.execute(
            "UPDATE scheduled_jobs SET schedule_status = :schedule_status, "
            "schedule_status_reason = :schedule_status_reason, "
            "next_run = :next_run, fire_at = :fire_at, jitter = :jitter WHERE id = :id",
            {
                "schedule_status": status,
                "schedule_status_reason": reason,
                "next_run": next_run,
                "fire_at": fire_at,
                "jitter": jitter,
                "id": db_id,
            },
        )
        await db.commit()

    async def clear_stale_job_timing(self, live_job_ids: list[int]) -> None:
        """Clear ``next_run``, ``fire_at`` and ``jitter`` on every scheduled_jobs row not in ``live_job_ids``.

        Args:
            live_job_ids: ``id`` of every job registered this session. Empty clears every row.
        """
        sql, params = build_clear_stale_job_timing_query(live_job_ids)
        db = self._db_service.db
        await db.execute(sql, params)
        await db.commit()

    async def mark_listener_cancelled(self, db_id: int) -> None:
        """Set ``removed_at`` to the current epoch time for the given listener row.

        This is the write body ``CommandExecutor.mark_listener_cancelled`` queues on the write queue when a
        listener is cancelled, so that the durable ``removed`` state survives memory removal.

        This method intentionally keeps "cancelled" terminology (unlike its scheduler
        counterpart ``mark_job_removed``) because the Bus's public API still uses
        ``Subscription.cancel()``/removal, not ``Job.remove()``/``Scheduler.remove_job()`` —
        see design/specs/090-registered-manual-jobs/design.md's Key Constraints section.

        Args:
            db_id: The ``id`` of the ``listeners`` row to mark as removed.
        """
        db = self._db_service.db
        await db.execute(
            "UPDATE listeners SET removed_at = :removed_at WHERE id = :id",
            {"removed_at": time.time(), "id": db_id},
        )
        await db.commit()

    async def reconcile_registrations(
        self,
        app_key: str,
        live_listener_ids: list[int],
        live_job_ids: list[int],
        *,
        instance_name: str | None = None,
    ) -> None:
        """Reconcile listener and job registrations for an app after initialization.

        Every listener not in the live ID set gets ``retired_at`` set to the current time, ``once=True``
        or not. Listener rows are never deleted here: the near-miss recorder may still hold misses for a
        listener that hasn't flushed yet, so the database alone can't say whether it has history.
        Retention deletes a retired listener once its executions and misses age out, and
        ``SessionManager.cleanup_stale_once_listeners`` deletes a ``once=True`` listener that already ran.

        Jobs not in the live ID set are deleted when they have no execution history, and retired when
        they do.

        Args:
            app_key: The app key to reconcile.
            live_listener_ids: IDs of currently active listener rows.
            live_job_ids: IDs of currently active scheduled_job rows.
            instance_name: When provided, scopes every query to this instance so restarting one
                instance does not retire or delete sibling instances' rows. When None (default),
                reconciliation is app_key-scoped only.
        """
        if is_framework_key(app_key):
            LOGGER.warning(
                "reconcile_registrations() called for app_key=%r — framework listeners are not reconciled; skipping",
                app_key,
            )
            return

        db = self._db_service.db
        now = time.time()

        async with write_transaction(db, self._db_service, f"reconciling registrations for {app_key}"):
            # Listeners are only ever retired here, never deleted: see the docstring.
            sql, params = build_retire_query(
                "listeners", app_key, live_listener_ids, now, only_with_history=False, instance_name=instance_name
            )
            await db.execute(sql, params)

            sql, params = build_delete_stale_jobs_query(app_key, live_job_ids, instance_name=instance_name)
            await db.execute(sql, params)

            sql, params = build_retire_query(
                "scheduled_jobs", app_key, live_job_ids, now, only_with_history=True, instance_name=instance_name
            )
            await db.execute(sql, params)

    async def best_effort_write(self, sql: str, params: dict[str, Any], drop_message: str, *log_args: object) -> None:
        """Execute and commit one write; a storage failure is logged at WARNING with a traceback and the write dropped.

        The single drop policy for telemetry rows that are not worth failing the caller over. ``drop_message`` and
        ``log_args`` are passed to the logger as a %-format string and its arguments.
        """
        db = self._db_service.db
        try:
            await db.execute(sql, params)
            await db.commit()
        except STORAGE_ERRORS:
            LOGGER.warning(drop_message, *log_args, exc_info=True)

    async def insert_blocking_event(self, event: BlockingEvent) -> None:
        """Insert a single blocking event row into the ``blocking_events`` table.

        Each detected Tier 1 or Tier 2 event produces exactly one row. No batching —
        blocking events are normally rare, so the overhead of one INSERT per event is
        acceptable. A DB write failure (disk full, lock contention) is logged here with
        app attribution and the row is dropped, rather than propagating as an
        unattributed failure report from the write worker.

        Args:
            event: The ``BlockingEvent`` record to persist.
        """
        await self.best_effort_write(
            """
            INSERT INTO blocking_events (
                session_id, app_key, instance_name,
                execution_id, tier, primitive, source_location,
                stall_duration_ms, detected_ts, source_tier, reason, frames
            ) VALUES (
                :session_id, :app_key, :instance_name,
                :execution_id, :tier, :primitive, :source_location,
                :stall_duration_ms, :detected_ts, :source_tier, :reason, :frames
            )
            """,
            blocking_event_insert_params(event),
            "Dropped blocking_events row (DB write failed) — tier=%s app=%s primitive=%s",
            event.tier,
            event.app_key,
            event.primitive,
        )

    async def insert_api_write(self, row: "ApiWriteRow") -> None:
        """Insert a ``pending`` ``api_writes`` row for a write being sent.

        A DB write failure is logged with the write's identity and the row dropped; its later outcome
        update then matches nothing.
        """
        await self.best_effort_write(
            """
            INSERT INTO api_writes (
                write_id, session_id, app_key, instance_name, execution_id,
                kind, operation, target, data, outcome, sent_ts
            ) VALUES (
                :write_id, :session_id, :app_key, :instance_name, :execution_id,
                :kind, :operation, :target, :data, 'pending', :sent_ts
            )
            """,
            api_write_insert_params(row),
            "Dropped api_writes row (DB write failed) — app=%s kind=%s write=%s",
            row.app_key,
            row.kind,
            row.write_id,
        )

    async def update_api_write_outcome(
        self,
        write_id: str,
        *,
        outcome: "ApiWriteOutcome",
        context_id: str | None,
        error_code: str | None,
        error_message: str | None,
        resolved_ts: float | None,
    ) -> None:
        """Set a pending write row's outcome; a row that already has one keeps it (first outcome wins).

        A DB write failure is logged and the row left as it was.
        """
        await self.best_effort_write(
            """
            UPDATE api_writes
            SET outcome = :outcome, context_id = :context_id, error_code = :error_code,
                error_message = :error_message, resolved_ts = :resolved_ts
            WHERE write_id = :write_id AND outcome = 'pending'
            """,
            {
                "write_id": write_id,
                "outcome": outcome,
                "context_id": context_id,
                "error_code": error_code,
                "error_message": error_message,
                "resolved_ts": resolved_ts,
            },
            "Dropped api_writes outcome update (DB write failed) — write=%s outcome=%s",
            write_id,
            outcome,
        )

    async def upsert_listener_misses(self, rows: "list[ListenerMissRow]") -> None:
        """Add a batch of near-miss rollups to ``listener_misses``, merging into rows already stored for their key.

        On a key already stored (listener, hour, reason, filter), ``count`` adds, ``first_ts`` keeps the earlier
        time, and the last-event columns change only when this rollup's last event is at least as recent, so a
        restart or app reload within the hour adds to its row. A row whose listener has since been deleted is
        skipped rather than failing the batch on the foreign key. Any failure rolls the batch back and re-raises.
        """
        if not rows:
            return
        db = self._db_service.db
        async with write_transaction(db, self._db_service, "listener miss upsert"):
            await db.executemany(_LISTENER_MISS_UPSERT_SQL, [listener_miss_params(row) for row in rows])

    async def persist_execution_batch(self, records: list[ExecutionRecord]) -> None:
        """Write a batch of unified execution records to the executions table.

        Args:
            records: Execution records to insert. All must have session_id set.
        """
        if not records:
            return

        db = self._db_service.db

        async with write_transaction(db, self._db_service, "execution batch insert"):
            params_list = [execution_insert_params(r) for r in records]
            await db.executemany(EXECUTION_INSERT_SQL, params_list)

    async def persist_execution_batch_with_fk_fallback(
        self, records: list[ExecutionRecord], registration_ids: "RegistrationIds"
    ) -> list[ExecutionRecord]:
        """Insert execution records row-by-row, dropping the ones that can't be kept (best-effort per record).

        Called by ``execution_pipeline.handle_fk_violation`` after a batch INSERT already
        failed with IntegrityError. Each record is inserted individually, so one whose listener
        or job row is missing (``registration_ids`` reports it) doesn't take the rest with it.
        Runs as one ``submit()`` call on the DB write queue, avoiding N round-trips.

        Returns the records that were dropped; every other record was committed.
        """
        db = self._db_service.db
        dropped: list[ExecutionRecord] = []

        if not records:
            return dropped

        async with write_transaction(db, self._db_service, "execution batch insert with FK fallback"):
            for record in records:
                params = execution_insert_params(record)
                fk_field = "listener_id" if record.kind == "handler" else "job_id"
                if not await try_insert_execution_row(db, params, fk_field, registration_ids):
                    dropped.append(record)

        return dropped

    async def insert_lifecycle_event(
        self, change: "LifecycleChange", *, session_id: int, details_json: str, ts: float
    ) -> None:
        """Insert a ``lifecycle_events`` row; a failed write is logged with the row's identity and dropped.

        Called by the write-queue worker for rows ``SessionManager.write_lifecycle_row`` queued. ``details_json`` is
        ``change.details`` already serialized, so a model that can't serialize is dropped before it is queued.
        """
        await self.best_effort_write(
            """
            INSERT INTO lifecycle_events (
                session_id, kind, app_key, instance_name, from_status, to_status, details, ts
            ) VALUES (
                :session_id, :kind, :app_key, :instance_name, :from_status, :to_status, :details, :ts
            )
            """,
            lifecycle_event_insert_params(change, session_id=session_id, details_json=details_json, ts=ts),
            "Dropped lifecycle_events row (DB write failed) — kind=%s app=%s %s -> %s",
            change.kind,
            change.app_key,
            change.from_status,
            change.to_status,
        )


def listener_miss_params(row: "ListenerMissRow") -> dict[str, object]:
    """The named SQL parameters of one ``listener_misses`` upsert row."""
    return {column: getattr(row, column) for column in _LISTENER_MISS_COLUMNS}


@contextlib.asynccontextmanager
async def write_transaction(db: aiosqlite.Connection, owner: LoggerOwner, context: str) -> AsyncIterator[None]:
    """Run the body in one explicit transaction: commit on success, roll back and re-raise on any failure.

    The explicit ``BEGIN`` is required because aiosqlite opens connections with ``isolation_level=None``
    (autocommit): without it each ``execute()`` in the body commits on its own and the rollback is a no-op.
    A failed rollback is logged through ``safe_rollback`` rather than replacing the original exception.
    """
    try:
        await db.execute(SQL_BEGIN)
        yield
        await db.commit()
    except Exception:  # any failure rolls back, then re-raises to the caller
        await safe_rollback(db, owner, context)
        raise


def is_fk_violation(exc: sqlite3.IntegrityError) -> bool:
    """Return True if the IntegrityError is a foreign key constraint violation.

    SQLite error messages for FK violations contain "FOREIGN KEY". Other
    IntegrityError subtypes (CHECK, NOT NULL, UNIQUE) use different messages.
    """
    return "FOREIGN KEY" in str(exc).upper()


async def try_insert_execution_row(
    db: aiosqlite.Connection,
    record_params: dict,
    fk_field: str,
    registration_ids: "RegistrationIds",
) -> bool:
    """Try to INSERT one row into executions; drop it if its listener or job row is missing.

    An execution must point at exactly one listener or job row (the table's CHECK), so a record whose row is
    missing can't be kept. ``registration_ids`` logs the first such drop per id and counts the rest.

    Args:
        db: An open aiosqlite connection.
        record_params: Named-parameter dict for the INSERT.
        fk_field: The FK column the record points through (``"listener_id"`` or ``"job_id"``).
        registration_ids: Reports a missing registration row once per id.

    Returns:
        True if the row was inserted, False if it was dropped.
    """
    try:
        await db.execute(EXECUTION_INSERT_SQL, record_params)
        return True
    except sqlite3.IntegrityError as exc:
        if is_fk_violation(exc):
            registration_ids.report_missing_row(fk_field, record_params[fk_field], LOGGER)
        else:
            LOGGER.error(
                "Non-FK IntegrityError on executions row (%s=%s) — dropping: %s",
                fk_field,
                record_params.get(fk_field),
                exc,
            )
        return False


async def commit_returning_id(db: aiosqlite.Connection, cursor: aiosqlite.Cursor) -> int:
    """Fetch the ``RETURNING id`` row of an upsert, commit, and return the id."""
    row = await cursor.fetchone()
    await db.commit()
    return row[0]  # pyright: ignore[reportOptionalSubscript] — RETURNING always yields one row
