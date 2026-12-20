"""The in-process id state behind synchronous listener and job registration.

A registration returns its ``db_id`` before its row is written, so the id is known in-process rather than read back
from ``INSERT ... RETURNING``. ``RegistrationIds`` holds, for ``listeners`` and ``scheduled_jobs``, a map from each
row's stored natural key to its id plus a counter for new ids, loaded once at startup. It is safe only because this
process is the single writer of ``hassette.db`` (``.claude/rules/core-services.md``).

Ids are never reused: the counter starts above both ``MAX(id)`` and ``sqlite_sequence``, the high-water mark
SQLite's ``AUTOINCREMENT`` keeps. Deleting a row doesn't prune its map entry, so re-registering a deleted key
reinserts its old id for that same key, never for a different one.

It also holds the ids whose row turned out missing when an execution pointed at them, so each such id is logged
once and the rest of its dropped executions are only counted.
"""

import typing
from logging import Logger

from hassette.core.pipeline_counters import PipelineCounter, PipelineCounters
from hassette.core.registration import ListenerRegistration, ScheduledJobRegistration
from hassette.core.telemetry.insert_params import job_insert_params, listener_insert_params, stored_instance_name

if typing.TYPE_CHECKING:
    import aiosqlite

ListenerKey = tuple[str, str, str, str]
"""A ``listeners`` row's natural key as stored: ``(app_key, instance_name, name, topic)``."""

JobKey = tuple[str, str, str]
"""A ``scheduled_jobs`` row's natural key as stored: ``(app_key, instance_name, job_name)``."""


class RegistrationIds:
    """Natural-key-to-id maps and id counters for registration rows, plus the missing-row ids already reported."""

    def __init__(self, counters: PipelineCounters) -> None:
        self.counters = counters
        self.listener_ids: dict[ListenerKey, int] = {}
        self.job_ids: dict[JobKey, int] = {}
        self.next_listener_id = 1
        self.next_job_id = 1
        self.reported_missing: set[tuple[str, int]] = set()
        """``(fk_field, id)`` pairs whose missing row has been logged once already."""

    async def load(self, db: "aiosqlite.Connection") -> None:
        """Load every stored key and id, and start each counter above every id the table has ever used."""
        async with db.execute("SELECT id, app_key, instance_name, name, topic FROM listeners") as cursor:
            self.listener_ids = {(row[1], row[2], row[3], row[4]): row[0] for row in await cursor.fetchall()}
        async with db.execute("SELECT id, app_key, instance_name, job_name FROM scheduled_jobs") as cursor:
            self.job_ids = {(row[1], row[2], row[3]): row[0] for row in await cursor.fetchall()}
        sequences: dict[str, int] = {}
        async with db.execute(
            "SELECT name, seq FROM sqlite_sequence WHERE name IN ('listeners', 'scheduled_jobs')"
        ) as cursor:
            sequences = {row[0]: row[1] for row in await cursor.fetchall()}
        self.next_listener_id = max([*self.listener_ids.values(), sequences.get("listeners", 0)], default=0) + 1
        self.next_job_id = max([*self.job_ids.values(), sequences.get("scheduled_jobs", 0)], default=0) + 1

    def row_id_for_listener(self, registration: ListenerRegistration) -> int:
        """Return the id of the row ``registration`` upserts, allocating one for a key never stored."""
        key = listener_key(registration)
        if (existing := self.listener_ids.get(key)) is not None:
            # A re-registration re-arms the missing-row ERROR, so a later, separate loss of the row is logged too.
            self.reported_missing.discard(("listener_id", existing))
            return existing
        row_id = self.listener_ids[key] = self.next_listener_id
        self.next_listener_id += 1
        return row_id

    def row_id_for_job(self, registration: ScheduledJobRegistration) -> int:
        """Return the id of the row ``registration`` upserts, allocating one for a key never stored."""
        key = job_key(registration)
        if (existing := self.job_ids.get(key)) is not None:
            # A re-registration re-arms the missing-row ERROR, as in row_id_for_listener.
            self.reported_missing.discard(("job_id", existing))
            return existing
        row_id = self.job_ids[key] = self.next_job_id
        self.next_job_id += 1
        return row_id

    def report_missing_row(self, fk_field: str, row_id: int, logger: Logger) -> None:
        """Record an execution dropped because its listener or job row is missing.

        The first drop per id logs one ERROR; later ones only count under
        ``PipelineCounter.EXECUTION_WRITE_MISSING_REGISTRATION``, so a busy listener whose row write failed doesn't
        turn into a log storm.
        """
        if (fk_field, row_id) in self.reported_missing:
            self.counters.increment(PipelineCounter.EXECUTION_WRITE_MISSING_REGISTRATION)
            return
        self.reported_missing.add((fk_field, row_id))
        logger.error(
            "Dropping executions of %s=%s: its registration row is missing "
            "(never written, or deleted after registration). Further drops for it are counted, not logged",
            fk_field,
            row_id,
        )


def listener_key(registration: ListenerRegistration) -> ListenerKey:
    """The natural key ``registration``'s row is stored under, read from ``listener_insert_params``."""
    params = listener_insert_params(registration)
    return (params["app_key"], params["instance_name"], params["name"], params["topic"])


def job_key(registration: ScheduledJobRegistration) -> JobKey:
    """The natural key ``registration``'s row is stored under, read from ``job_insert_params``."""
    params = job_insert_params(registration)
    return (params["app_key"], params["instance_name"], params["job_name"])


def require_storable_key(registration: ListenerRegistration | ScheduledJobRegistration) -> None:
    """Raise now if ``registration`` has no natural key to store its row under, before the caller changes state.

    Raises:
        ValueError: An app-tier registration has no instance name (see ``stored_instance_name``).
    """
    stored_instance_name(registration.app_key, registration.instance_name, registration.source_tier)
