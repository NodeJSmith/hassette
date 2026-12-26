"""BusService/SchedulerService factories for tests/unit/core/."""

import asyncio
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, MagicMock

from hassette.bus.duration_hold import DurationHoldManager
from hassette.bus.router import Router
from hassette.clock import Clock
from hassette.core.bus_service import BusService
from hassette.core.dispatch_tracker import DispatchTracker
from hassette.core.duration_hold_adapters import compute_elapsed, make_synthetic_state_event
from hassette.core.event_filter import EventFilter
from hassette.core.scheduler_service import SchedulerService
from hassette.dispatch_slots import DispatchSlots
from hassette.scheduler.classes import Job
from hassette.testing.config import TEST_CONFIG_TIMEOUT_SECONDS
from hassette.utils.warn_pacer import WarnPacer
from tests.support.task_buckets import make_closing_task_bucket

if TYPE_CHECKING:
    from hassette.scheduler.scheduler import Scheduler


def make_bus_service(
    *, config_timeout: float | None = TEST_CONFIG_TIMEOUT_SECONDS, max_concurrent_dispatches: int = 50
) -> BusService:
    """Create a BusService with mocked internals, bypassing Resource.__init__."""
    svc = BusService.__new__(BusService)
    svc.hassette = MagicMock()
    svc.hassette.clock = Clock()
    svc.hassette.config.lifecycle.event_handler_timeout_seconds = config_timeout
    svc.hassette.config.lifecycle.max_concurrent_dispatches = max_concurrent_dispatches
    svc.hassette.config.bus_excluded_domains = ()
    svc.hassette.config.bus_excluded_entities = ()
    svc.hassette.config.logging.all_hass_events = False
    svc.hassette.config.logging.all_hassette_events = False
    svc._executor = MagicMock()
    svc._executor.execute = AsyncMock()
    svc._executor.register_listener = MagicMock(return_value=0)
    svc.logger = MagicMock()
    svc._config_resolver = lambda: config_timeout
    svc._event_filter = EventFilter(
        excluded_domains=(),
        excluded_entities=(),
        logger=svc.logger,
    )
    svc.router = Router()
    task_bucket = MagicMock()
    task_bucket.spawn = MagicMock(side_effect=lambda coro, **_kw: asyncio.create_task(coro))
    # The service is running; a truthy MagicMock here would make listeners built on it skip every invocation.
    task_bucket.shutdown_stage_finished = False
    svc.task_bucket = task_bucket
    svc._duration_hold = DurationHoldManager(
        executor=svc._executor,
        config_resolver=svc._config_resolver,
        state_reader=lambda _entity_id: None,
        remove_listener=lambda _listener: None,
        router=svc.router,
        logger=svc.logger,
        make_synthetic_event=make_synthetic_state_event,
        compute_elapsed=compute_elapsed,
        record_predicate_failure=svc.record_predicate_failure_safely,
    )
    svc.dispatch_tracker = DispatchTracker(svc.logger)
    svc.dispatch_slots = DispatchSlots(max_concurrent_dispatches)
    svc.saturation_warn_pacer = WarnPacer()
    return svc


def make_scheduler_service(
    *,
    config_timeout: float | None = TEST_CONFIG_TIMEOUT_SECONDS,
    behind_schedule_threshold: float = 60,
) -> SchedulerService:
    """Create a SchedulerService with mocked internals, bypassing Resource.__init__."""
    svc = SchedulerService.__new__(SchedulerService)
    svc.hassette = MagicMock()
    svc.hassette.config.scheduler.behind_schedule_threshold_seconds = behind_schedule_threshold
    svc.hassette.config.scheduler.job_timeout_seconds = config_timeout
    svc._jobs_by_id = {}
    svc.logger = MagicMock()
    svc._sleep_task = None
    svc._dispatches_started = 0
    svc.hassette.clock = Clock()

    svc._job_queue = MagicMock()
    svc._job_queue.add = MagicMock(return_value=None)
    svc._job_queue.remove_job = MagicMock(return_value=True)

    svc._executor = MagicMock()
    svc._executor.execute = AsyncMock()
    svc._executor.mark_job_status = AsyncMock()

    svc.task_bucket = make_closing_task_bucket()
    svc.task_bucket.make_async_adapter = MagicMock(side_effect=lambda fn: fn)

    return svc


def attach_mock_scheduler(job: Job, scheduler: MagicMock | None = None) -> MagicMock:
    """Give `job` a mock owning Scheduler (a new one unless `scheduler` is given), as Scheduler.add_job does.

    ``Job.notify_removed`` reaches the owner through that back-reference, so the returned mock's
    ``_on_job_removed`` records every removal notice the service sends. Its owner is set to running: a bare
    ``MagicMock`` owner is truthy everywhere, so the service would take it for one that is stopping.
    """
    if scheduler is None:
        scheduler = MagicMock()
    scheduler.task_bucket.shutdown_stage_finished = False
    scheduler.parent.shutting_down = False
    scheduler.parent.shutdown_event.is_set.return_value = False
    job._scheduler = cast("Scheduler", scheduler)
    return scheduler
