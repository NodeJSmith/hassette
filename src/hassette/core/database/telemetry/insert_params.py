"""Named-parameter builders for telemetry rows, and the INSERT and upsert SQL derived from their keys."""

import json
from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING, Any

import meteorjson
from hassette_wire import ExecutionStatus, ScheduleStatus, SourceTier

from hassette.config.classes import AppManifest
from hassette.core.execution_record import ExecutionRecord
from hassette.core.registration import ListenerRegistration, ScheduledJobRegistration
from hassette.schemas.log_models import BlockingEvent
from hassette.types.types import FRAMEWORK_APP_KEY
from hassette.utils.stack_frames import encode_frames

if TYPE_CHECKING:
    from hassette.core.api_write_recorder import ApiWriteRow
    from hassette.core.database.telemetry.lifecycle_rows import LifecycleChange

TRIGGER_COLUMNS: dict[str, str] = {
    "trigger_topic": "topic",
    "trigger_entity_id": "entity_id",
    "trigger_old_value": "old_value",
    "trigger_new_value": "new_value",
    "trigger_context_id": "context_id",
    "trigger_parent_id": "parent_id",
    "trigger_origin": "origin",
}
"""``executions`` column → ``ExecutionTrigger`` field: the columns that describe the event a handler ran for.

The execution INSERT, the ``listener_misses`` upsert and the SELECT lists that read them back are built from it, so a
column added here is always written and read. ``trigger_mode`` isn't one of them: job rows have it too.
"""


def quoted_column_list(columns: Iterable[str]) -> str:
    """Return ``columns`` as a comma-separated list, each quoted so a reserved word such as ``group`` is valid."""
    return ", ".join(f'"{column}"' for column in columns)


def build_insert_sql(table: str, columns: Collection[str]) -> str:
    """Build an INSERT that binds each column to the named parameter of the same name.

    Pass a param builder's dict as ``columns`` so the statement and its parameters can't disagree: sqlite3 ignores
    a parameter the statement doesn't name, so a column missing from a hand-written list would never be stored.
    """
    placeholders = ", ".join(f":{column}" for column in columns)
    return f"INSERT INTO {table} ({quoted_column_list(columns)}) VALUES ({placeholders})"


def build_upsert_sql(table: str, columns: Collection[str], conflict: Collection[str]) -> str:
    """Build the upsert for a registration table (``listeners`` or ``scheduled_jobs``).

    The statement also binds ``:id``, which the caller adds to the param builder's dict. On conflict the stored row
    keeps its id and natural key, every other column is overwritten, and ``retired_at`` and ``removed_at`` are
    cleared because the registration is live again.

    Args:
        table: The table to write.
        columns: The param builder's keys, without ``id``.
        conflict: The natural-key columns, matching the table's unique index.
    """
    updates = ", ".join(f'"{column}" = excluded."{column}"' for column in columns if column not in conflict)
    return (
        f"{build_insert_sql(table, ('id', *columns))} "
        f"ON CONFLICT({quoted_column_list(conflict)}) "
        f"DO UPDATE SET {updates}, retired_at = NULL, removed_at = NULL"
    )


def execution_insert_params(record: ExecutionRecord) -> dict[str, Any]:
    """Build the named-parameter dict for an executions INSERT.

    Booleans are passed as-is; sqlite3 binds them as integer 1/0.
    Columns match the ``executions`` table schema (001.sql original; 004.sql adds ``thread_leaked``;
    023.sql adds the event-summary ``trigger_*`` columns).

    Args:
        record: The unified execution record to convert.

    Returns:
        A dict of named parameters ready for ``db.execute()`` or
        ``db.executemany()``.
    """
    return {
        "kind": record.kind,
        "listener_id": record.listener_id,
        "job_id": record.job_id,
        "session_id": record.session_id,
        "execution_start_ts": record.execution_start_ts,
        "duration_ms": record.duration_ms,
        "status": record.status,
        "error_type": record.error_type,
        "error_message": record.error_message,
        "error_traceback": record.error_traceback,
        "is_di_failure": record.is_di_failure,
        "source_tier": record.source_tier,
        "execution_id": record.execution_id,
        **{column: getattr(record, column) for column in TRIGGER_COLUMNS},
        "trigger_mode": record.trigger_mode,
        "retry_count": record.retry_count,
        "attempt_number": record.attempt_number,
        "args_json": record.args_json,
        "kwargs_json": record.kwargs_json,
        "thread_leaked": record.thread_leaked,
    }


# Every execution row inserts the same columns, so derive the INSERT statement once from a
# representative record's parameter keys. The batch and FK-fallback paths share this constant,
# which makes it impossible for them to build mismatched column lists.
EXECUTION_INSERT_SQL = build_insert_sql(
    "executions",
    execution_insert_params(
        ExecutionRecord(
            kind="handler", session_id=None, execution_start_ts=0.0, duration_ms=0.0, status=ExecutionStatus.SUCCESS
        )
    ),
)


def stored_instance_name(app_key: str, instance_name: str | None, source_tier: SourceTier) -> str:
    """Return the ``instance_name`` a registration row stores, the only code that knows the reserved framework name.

    SQLite treats NULLs as distinct in a unique index, so a NULL name would never hit ``ON CONFLICT`` and every
    restart would insert a duplicate row. Framework resources have no instance name, so they store
    ``FRAMEWORK_APP_KEY``, which the instance-name charset makes impossible for an app.

    An empty name counts as missing, because ``AppConfig`` defaults to ``""`` when an App is constructed directly.
    Two such apps under one key would otherwise overwrite each other's rows.

    Raises:
        ValueError: An app-tier registration's instance name is ``None`` or empty.
    """
    if source_tier == "framework":
        return FRAMEWORK_APP_KEY
    if not instance_name:
        raise ValueError(f"App-tier registration for {app_key!r} has no instance name")
    return instance_name


def listener_insert_params(registration: ListenerRegistration) -> dict[str, Any]:
    """Build the named-parameter dict for a listeners INSERT.

    Args:
        registration: The listener registration data.

    Returns:
        A dict of named parameters ready for ``db.execute()``.
    """
    return {
        "app_key": registration.app_key,
        "instance_name": stored_instance_name(
            registration.app_key, registration.instance_name, registration.source_tier
        ),
        "handler_method": registration.handler_method,
        "topic": registration.topic,
        "debounce": registration.debounce,
        "throttle": registration.throttle,
        "once": registration.once,
        "predicate_description": registration.predicate_description,
        "human_description": registration.human_description,
        "filters": json.dumps(registration.filters),
        "source_location": registration.source_location,
        "registration_source": registration.registration_source,
        "name": registration.name,
        "source_tier": registration.source_tier,
        "immediate": registration.immediate,
        "duration": registration.duration,
        "entity_id": registration.entity_id,
        "mode": registration.mode,
        "backpressure": registration.backpressure,
    }


# Derived like EXECUTION_INSERT_SQL: only the keys matter, so the values are placeholders. The framework tier is
# required, because stored_instance_name() rejects an app registration with no instance name.
LISTENER_UPSERT_SQL = build_upsert_sql(
    "listeners",
    listener_insert_params(
        ListenerRegistration(
            app_key=FRAMEWORK_APP_KEY,
            instance_name=None,
            handler_method="",
            topic="",
            debounce=None,
            throttle=None,
            once=False,
            predicate_description=None,
            human_description=None,
            source_location="",
            registration_source=None,
            name="",
            source_tier="framework",
        )
    ),
    conflict=("app_key", "instance_name", "name", "topic"),
)


def job_insert_params(registration: ScheduledJobRegistration) -> dict[str, Any]:
    """Build the named-parameter dict for a scheduled_jobs INSERT.

    Args:
        registration: The scheduled job registration data.

    Returns:
        A dict of named parameters ready for ``db.execute()``.
    """
    return {
        "app_key": registration.app_key,
        "instance_name": stored_instance_name(
            registration.app_key, registration.instance_name, registration.source_tier
        ),
        "job_name": registration.job_name,
        "handler_method": registration.handler_method,
        "trigger_type": registration.trigger_type,
        "trigger_label": registration.trigger_label,
        "trigger_detail": registration.trigger_detail,
        "repeat": 0,  # repeat is always 0 for new-style jobs; triggers handle recurrence
        "args_json": registration.args_json,
        "kwargs_json": registration.kwargs_json,
        "source_location": registration.source_location,
        "registration_source": registration.registration_source,
        "source_tier": registration.source_tier,
        "group": registration.group,
        "mode": registration.mode,
        "predicate_description": registration.predicate_description,
        "human_description": registration.human_description,
        "schedule_status": registration.schedule_status,
        "schedule_status_reason": registration.schedule_status_reason,
        "next_run": registration.next_run,
        "fire_at": registration.fire_at,
        "jitter": registration.jitter,
    }


# Derived like EXECUTION_INSERT_SQL: only the keys matter, so the values are placeholders. The framework tier is
# required, because stored_instance_name() rejects an app registration with no instance name.
JOB_UPSERT_SQL = build_upsert_sql(
    "scheduled_jobs",
    job_insert_params(
        ScheduledJobRegistration(
            app_key=FRAMEWORK_APP_KEY,
            instance_name=None,
            job_name="",
            handler_method="",
            trigger_type="",
            trigger_label="",
            trigger_detail=None,
            args_json="",
            kwargs_json="",
            source_location="",
            registration_source=None,
            schedule_status=ScheduleStatus.SCHEDULED,
            source_tier="framework",
        )
    ),
    conflict=("app_key", "instance_name", "job_name"),
)


def manifest_insert_params(manifest: AppManifest) -> dict[str, Any]:
    """Build the named-parameter dict for an app_manifests UPSERT.

    Only static metadata is stored. These fields are left out on purpose:

    - ``app_config`` is user data, served separately with masking.
    - ``app_dir`` has no reader for a stored copy: code that needs it uses the in-memory manifest.
    - ``full_path`` is derivable and specific to the machine.
    - ``store_key`` and ``store_shared`` are runtime store settings.

    Args:
        manifest: The app manifest to convert.

    Returns:
        A dict of named parameters ready for ``db.execute()``.
    """
    # DB-params layer. Why it overlaps app_summary_from() on purpose: see the comment there.
    return {
        "app_key": manifest.app_key,
        "class_name": manifest.class_name,
        "display_name": manifest.display_name,
        "description": manifest.description,
        "filename": manifest.filename,
        "enabled": manifest.enabled,
        "autostart": manifest.autostart,
    }


def blocking_event_insert_params(event: BlockingEvent) -> dict[str, Any]:
    """Build the named-parameter dict for a blocking_events INSERT.

    Args:
        event: The blocking event to convert.

    Returns:
        A dict of named parameters ready for ``db.execute()``.
    """
    return {
        "session_id": event.session_id,
        "app_key": event.app_key,
        "instance_name": event.instance_name,
        "execution_id": event.execution_id,
        "tier": event.tier,
        "primitive": event.primitive,
        "source_location": event.source_location,
        "stall_duration_ms": event.stall_duration_ms,
        "detected_ts": event.detected_ts,
        "source_tier": event.source_tier,
        "reason": event.reason,
        "frames": encode_frames(event.frames),
    }


def api_write_insert_params(row: "ApiWriteRow") -> dict[str, Any]:
    """Build the named-parameter dict for an api_writes INSERT.

    ``outcome`` always starts as ``"pending"``; ``update_api_write_outcome`` stores the real one later.

    Args:
        row: The write being sent.

    Returns:
        A dict of named parameters ready for ``db.execute()``.
    """
    return {
        "write_id": row.write_id,
        "session_id": row.session_id,
        "app_key": row.app_key,
        "instance_name": row.instance_name,
        "execution_id": row.execution_id,
        "kind": row.kind,
        "operation": row.operation,
        "target": None if row.target is None else meteorjson.dumps(row.target).decode(),
        "data": row.data,
        "outcome": "pending",
        "sent_ts": row.sent_ts,
    }


def lifecycle_event_insert_params(
    change: "LifecycleChange", *, session_id: int, details_json: str, ts: float
) -> dict[str, Any]:
    """Build the named-parameter dict for a lifecycle_events INSERT.

    Args:
        change: The lifecycle change to convert.
        session_id: The session the change happened in.
        details_json: ``change.details`` already serialized.
        ts: When the change happened, as a Unix epoch float.

    Returns:
        A dict of named parameters ready for ``db.execute()``.
    """
    return {
        "session_id": session_id,
        "kind": change.kind,
        "app_key": change.app_key,
        "instance_name": change.instance_name,
        "from_status": change.from_status,
        "to_status": change.to_status,
        "details": details_json,
        "ts": ts,
    }
