"""Unit tests for AppHandler's per-instance facade delegate methods.

Covers the thin reload_instance/stop_instance/start_instance delegates that forward to
AppLifecycleService — analogous to start_app/stop_app/reload_app, which are already
exercised indirectly via lifecycle-level tests but not as direct AppHandler-facade calls.

Uses the shared `app_handler` fixture from conftest.py (also used by
test_app_handler_readiness.py).
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from hassette.core.app_lifecycle.handler import AppHandler


class TestAppHandlerInstanceFacade:
    async def test_reload_instance_delegates_to_lifecycle(self, app_handler: AppHandler) -> None:
        """reload_instance() forwards app_key, instance name, and force_reload to the lifecycle service."""
        app_handler.lifecycle.reload_instance = AsyncMock()

        await app_handler.reload_instance("test_app", "beta", force_reload=True)

        app_handler.lifecycle.reload_instance.assert_awaited_once_with("test_app", "beta", force_reload=True)

    async def test_stop_instance_delegates_to_lifecycle(self, app_handler: AppHandler) -> None:
        """stop_instance() forwards app_key and instance name to the lifecycle service."""
        app_handler.lifecycle.stop_instance = AsyncMock()

        await app_handler.stop_instance("test_app", "beta")

        app_handler.lifecycle.stop_instance.assert_awaited_once_with("test_app", "beta")

    async def test_start_instance_delegates_to_lifecycle(self, app_handler: AppHandler) -> None:
        """start_instance() forwards app_key and instance name to the lifecycle service."""
        app_handler.lifecycle.start_instance = AsyncMock()

        await app_handler.start_instance("test_app", "alpha")

        app_handler.lifecycle.start_instance.assert_awaited_once_with("test_app", "alpha")

    def test_is_action_in_progress_delegates_to_lifecycle(self, app_handler: AppHandler) -> None:
        """is_action_in_progress() returns the lifecycle service's answer for the app key."""
        app_handler.lifecycle.is_action_in_progress = MagicMock(return_value=True)

        assert app_handler.is_action_in_progress("test_app") is True

        app_handler.lifecycle.is_action_in_progress.assert_called_once_with("test_app")

    def test_get_rejects_a_positional_instance_name(self, app_handler: AppHandler) -> None:
        """get() takes the instance name by keyword, so a stale positional index raises instead of returning None."""
        with pytest.raises(TypeError):
            app_handler.get("x", 0)  # pyright: ignore[reportCallIssue]
