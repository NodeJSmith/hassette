"""AppBootstrapCoordinator's held release wait reports its own failure."""

import asyncio
from typing import cast
from unittest.mock import AsyncMock, MagicMock

from hassette.core.app_lifecycle.bootstrap_coordinator import AppBootstrapCoordinator
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS
from tests.support.mock_hassette import make_mock_hassette


async def test_a_failed_release_wait_is_reported_not_absorbed() -> None:
    """The coordinator holds the wait until shutdown drains it, which would swallow its failure; apps would then
    never start with nothing logged.
    """
    hassette = make_mock_hassette(sealed=False)
    crash = RuntimeError("initial sync failed")
    hassette.state_proxy.wait_initial_state_capability = AsyncMock(side_effect=crash)
    coordinator = AppBootstrapCoordinator(hassette=hassette)

    await coordinator.on_initialize()
    task = coordinator._bootstrap_task
    assert task is not None
    await asyncio.wait([task], timeout=HANG_GUARD_TIMEOUT_SECONDS)
    await asyncio.sleep(0)  # done-callbacks run on the next loop pass

    cast("MagicMock", hassette.report_failure).assert_called_once_with(coordinator, crash, note=None)
    await coordinator.on_shutdown()
