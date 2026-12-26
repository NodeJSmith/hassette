"""Helpers for tests that write ``listeners`` / ``scheduled_jobs`` rows and wait on ``hassette.db`` writes.

Registration allocates row ids in process (``RegistrationIds``) and queues the row write, so these give tests the id
production would give a row and a way to wait until queued writes have run.
"""

import typing

from hassette.core.database.telemetry.repository import TelemetryRepository
from hassette.core.pipeline_counters import PipelineCounters
from hassette.core.registration import ListenerRegistration, ScheduledJobRegistration
from hassette.core.registration_ids import RegistrationIds
from tests.support.helpers import async_noop

if typing.TYPE_CHECKING:
    from hassette.core.database.service import DatabaseService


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
