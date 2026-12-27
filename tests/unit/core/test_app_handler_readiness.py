"""Unit tests for AppHandler readiness and bootstrap in serve().

Uses the shared `app_handler`/`app_handler_mock_hassette` fixtures from conftest.py (also
used by test_app_handler_facade.py).
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

from hassette_wire import ResourceStatus

from hassette.core.app_lifecycle.bootstrap_coordinator import AppBootstrapCoordinator
from hassette.core.app_lifecycle.handler import AppHandler
from hassette.resources.lifecycle import mark_ready
from hassette.utils.service_utils import cancel_and_drain
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS


class TestAppHandlerReadiness:
    def test_depends_on_bootstrap_coordinator_only(self) -> None:
        assert AppHandler.depends_on == [AppBootstrapCoordinator]

    async def test_not_ready_after_on_initialize(self, app_handler: AppHandler) -> None:
        """on_initialize must NOT mark AppHandler ready — readiness deferred to after_initialize."""
        await app_handler.on_initialize()

        assert not app_handler.is_ready()

    async def test_ready_while_serve_waits_for_the_release(
        self, app_handler: AppHandler, app_handler_mock_hassette: AsyncMock
    ) -> None:
        """AppHandler is ready before Home Assistant connects, and serve() starts nothing until then."""
        waiting = asyncio.Event()

        async def never_released() -> None:
            waiting.set()
            await asyncio.Event().wait()

        app_handler_mock_hassette.app_bootstrap_coordinator.is_released.return_value = False
        app_handler_mock_hassette.app_bootstrap_coordinator.wait_released = AsyncMock(side_effect=never_released)

        await app_handler.after_initialize()
        serve_task = asyncio.create_task(app_handler.serve())
        await asyncio.wait_for(waiting.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

        assert app_handler.is_ready()
        assert app_handler.has_bootstrapped() is False
        assert not serve_task.done()
        await cancel_and_drain(serve_task)

    async def test_failed_bootstrap_is_reported_as_this_required_service_failing(
        self, app_handler: AppHandler, app_handler_mock_hassette: AsyncMock
    ) -> None:
        """A bootstrap failure ends serve(), so it reaches Hassette as an ordinary failure report (spec 134 D14)."""
        error = RuntimeError("app init exploded")
        app_handler.lifecycle.run_pass = AsyncMock(side_effect=error)
        mark_ready(app_handler, reason="wired")

        await asyncio.wait_for(app_handler._serve_wrapper(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

        app_handler_mock_hassette.report_service_failure.assert_called_once_with(app_handler, error)
        assert app_handler.status == ResourceStatus.FAILED
        assert not app_handler.is_ready(), "a failed bootstrap clears readiness"
        assert app_handler.has_bootstrapped() is False


class TestAppBootstrapCoordinator:
    async def test_becomes_ready_before_release_and_cancels_wait_on_shutdown(
        self, app_handler_mock_hassette: AsyncMock
    ) -> None:
        gate = asyncio.Event()
        entered = asyncio.Event()

        async def blocked_wait(*, timeout: float | None = None) -> bool:
            del timeout
            entered.set()
            await gate.wait()
            return True

        app_handler_mock_hassette.state_proxy = MagicMock()
        app_handler_mock_hassette.state_proxy.wait_initial_state_capability = AsyncMock(side_effect=blocked_wait)
        coordinator = AppBootstrapCoordinator(app_handler_mock_hassette)

        await coordinator.on_initialize()
        await asyncio.wait_for(entered.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

        assert coordinator.is_ready()
        assert coordinator.is_released() is False

        await coordinator.shutdown()

        assert coordinator.shutdown_completed is True

    async def test_releases_after_initial_state_capability(self, app_handler_mock_hassette: AsyncMock) -> None:
        app_handler_mock_hassette.state_proxy = MagicMock()
        app_handler_mock_hassette.state_proxy.wait_initial_state_capability = AsyncMock(return_value=True)
        coordinator = AppBootstrapCoordinator(app_handler_mock_hassette)

        await coordinator.on_initialize()

        released = await coordinator.wait_released(timeout=HANG_GUARD_TIMEOUT_SECONDS)

        assert released is True
        assert coordinator.is_released() is True
        await coordinator.shutdown()
