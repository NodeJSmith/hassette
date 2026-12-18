"""A job's removal callback fires through and after its Scheduler's teardown (#4875).

Each job reaches its owning Scheduler through ``job._scheduler``, so ``SchedulerService`` notifies the
owner on every removal path: during the owner's shutdown, on the walk-away path
(``AppLifecycleInstances.remove_instance_registrations``, which calls ``remove_all_jobs`` without
``on_shutdown``), and on any removal after the owner is gone. The owner's handler writes nothing;
``SchedulerService`` persists ``removed_at`` on every removal, shutdown included.
"""

from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from tests.support.helpers import noop

if TYPE_CHECKING:
    from collections.abc import Callable

    from hassette.config.config import HassetteConfig
    from hassette.testing import HassetteHarness


@pytest.mark.parametrize("via_shutdown", [True, False], ids=["shutdown", "walk_away"])
async def test_job_removal_callback_fires_during_and_after_owner_teardown(
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
    test_config: "HassetteConfig",
    via_shutdown: bool,
) -> None:
    async with hassette_harness(test_config).with_bus().with_scheduler() as harness:
        scheduler = harness.scheduler
        job = await scheduler.run_in(noop, 3600, name="teardown_job", group="teardown_group")
        assert job.db_id is not None

        with patch.object(scheduler, "_on_job_removed", wraps=scheduler._on_job_removed) as on_removed:
            if via_shutdown:
                await scheduler.on_shutdown()
            else:
                await scheduler.remove_all_jobs()

            on_removed.assert_called_once_with(job)

        assert scheduler._jobs_by_name == {}
        assert scheduler._jobs_by_group == {}
        assert job.db_id not in harness.scheduler_service._jobs_by_id
        harness.mock_executor.mark_job_removed.assert_awaited_once_with(job.db_id)

        # A late removal notice, after the owner is gone, prunes nothing and raises nothing.
        job.notify_removed()

        assert scheduler._jobs_by_name == {}
        assert scheduler._jobs_by_group == {}
