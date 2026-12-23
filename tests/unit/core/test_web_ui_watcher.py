"""Unit tests for WebUiWatcherService."""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest
from watchfiles import Change

from hassette.core.web_ui_watcher import _WATCH_DIRS, _WEB_DIR, WebUiWatcherService, _change_kind
from tests.support.factories import make_bypassed_service
from tests.support.mock_hassette import make_mock_hassette


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/static/css/style.css", "css"),
        ("/a/b/c/theme.css", "css"),
        ("/static/js/app.js", "js"),
        ("/static/js/ws-handler.js", "js"),
        ("/templates/base.html", "template"),
        ("/templates/macros/ui.html", "template"),
        ("/static/img/logo.png", "template"),
        ("/path/to/file", "template"),
        ("/path/to/component.jsx", "template"),
        ("/path/to/notcss", "template"),
    ],
)
def test_change_kind(path: str, expected: str) -> None:
    assert _change_kind(path) == expected


def test_web_dir_points_to_web_package() -> None:
    assert _WEB_DIR.name == "web"
    assert (_WEB_DIR / "static").exists()


def test_watch_dirs_contains_static() -> None:
    assert _WEB_DIR / "static" in _WATCH_DIRS


@pytest.fixture
def mock_hassette() -> MagicMock:
    hassette = make_mock_hassette(sealed=False)
    hassette.runtime_query_service = MagicMock()
    hassette.runtime_query_service.put_to_clients = MagicMock()
    return hassette


@pytest.fixture
def watcher(mock_hassette: MagicMock) -> WebUiWatcherService:
    return make_bypassed_service(WebUiWatcherService, mock_hassette)


async def test_on_initialize_marks_ready_when_disabled(watcher: WebUiWatcherService) -> None:
    watcher.hassette.config.web_api.ui_hot_reload = False
    await watcher.on_initialize()
    assert watcher.is_ready()
    assert "disabled" in (watcher._ready_reason or "").lower()


async def test_on_initialize_does_not_mark_ready_when_enabled(watcher: WebUiWatcherService) -> None:
    watcher.hassette.config.web_api.ui_hot_reload = True
    await watcher.on_initialize()
    assert not watcher.is_ready()


async def test_serve_waits_on_shutdown_when_disabled(watcher: WebUiWatcherService) -> None:
    """When disabled, serve() blocks on shutdown_event and never broadcasts."""
    watcher.hassette.config.web_api.ui_hot_reload = False
    # Set shutdown immediately so serve() returns
    watcher.shutdown_event.set()
    await watcher.serve()
    cast("MagicMock", watcher.hassette.runtime_query_service).put_to_clients.assert_not_called()


async def test_serve_returns_early_when_no_watch_dirs(watcher: WebUiWatcherService) -> None:
    """When enabled but watch dirs don't exist, serve() logs warning and returns."""
    watcher.hassette.config.web_api.ui_hot_reload = True
    with patch(
        "hassette.core.web_ui_watcher._WATCH_DIRS",
        [Path("/nonexistent/static"), Path("/nonexistent/templates")],
    ):
        await watcher.serve()
    cast("MagicMock", watcher.logger).warning.assert_called_once()
    cast("MagicMock", watcher.hassette.runtime_query_service).put_to_clients.assert_not_called()


async def serve_one_batch(watcher: WebUiWatcherService, *relative_paths: str) -> list[dict[str, Any]]:
    """Run ``serve()`` with hot reload on over one batch of files changed under the web package.

    Returns the messages broadcast to clients.
    """

    async def fake_awatch(*_args: object, **_kwargs: object) -> AsyncIterator[set[tuple[Change, str]]]:
        yield {(Change.modified, str(_WEB_DIR / path)) for path in relative_paths}

    watcher.hassette.config.web_api.ui_hot_reload = True
    with patch("hassette.core.web_ui_watcher.awatch", side_effect=fake_awatch):
        await watcher.serve()
    put_to_clients = cast("MagicMock", watcher.hassette.runtime_query_service).put_to_clients
    return [call.args[0] for call in put_to_clients.call_args_list]


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("static/css/style.css", "css"),
        ("static/js/app.js", "js"),
        ("templates/pages/dashboard.html", "template"),
    ],
)
async def test_file_change_broadcasts_dev_reload(watcher: WebUiWatcherService, path: str, kind: str) -> None:
    messages = await serve_one_batch(watcher, path)

    assert watcher.is_ready()
    assert messages == [{"type": "dev_reload", "data": {"path": path, "kind": kind}}]


async def test_each_file_in_a_batch_is_broadcast(watcher: WebUiWatcherService) -> None:
    messages = await serve_one_batch(watcher, "static/css/style.css", "static/js/app.js")

    assert len(messages) == 2
    assert {message["data"]["kind"] for message in messages} == {"css", "js"}
