"""Unit tests for FileWatcherService."""

import asyncio
import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from watchfiles import Change

from hassette.core import file_watcher as file_watcher_module
from hassette.core.file_watcher import FileWatcherService
from hassette.events import AnyEvent
from hassette.events.hassette import HassetteFileWatcherEvent
from tests.support.factories import make_bypassed_service
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS
from tests.support.mock_hassette import make_mock_hassette


@pytest.fixture
def mock_hassette() -> MagicMock:
    return make_mock_hassette(sealed=False)


@pytest.fixture
def watcher(mock_hassette: MagicMock) -> FileWatcherService:
    return make_bypassed_service(FileWatcherService, mock_hassette)


async def test_on_initialize_marks_ready_when_disabled(watcher: FileWatcherService) -> None:
    watcher.hassette.config.file_watcher.watch_files = False
    await watcher.on_initialize()
    assert watcher.is_ready()
    assert "disabled" in (watcher._ready_reason or "").lower()


async def test_on_initialize_does_not_mark_ready_when_enabled(watcher: FileWatcherService) -> None:
    watcher.hassette.config.file_watcher.watch_files = True
    await watcher.on_initialize()
    assert not watcher.is_ready()


async def test_serve_blocks_on_shutdown_event_when_disabled(watcher: FileWatcherService) -> None:
    """When disabled, serve() parks on shutdown_event instead of returning immediately.

    A serve() that returns goes through handle_stop(), which calls mark_not_ready() --
    see .claude/rules/resource-lifecycle.md. If serve() returned right away here, the
    disabled-but-ready service would immediately be marked not-ready again.
    """
    watcher.hassette.config.file_watcher.watch_files = False
    task = asyncio.create_task(watcher.serve())
    await asyncio.sleep(0)
    assert not task.done(), "serve() returned immediately instead of blocking on shutdown_event"

    watcher.shutdown_event.set()
    await asyncio.wait_for(task, timeout=HANG_GUARD_TIMEOUT_SECONDS)


class TestResavedFiles:
    """watchfiles' polling compares whole-second mtimes, so it reports one save and misses another in that second.

    Its ``awatch`` is replaced by one that reports a single save and then nothing.
    """

    @pytest.fixture
    def app_file(self, tmp_path: Path) -> Path:
        path = tmp_path.resolve() / "app.py"
        path.write_text("VALUE = 1\n")
        return path

    @pytest.fixture(autouse=True)
    def one_reported_save(self, watcher: FileWatcherService, app_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        async def awatch(*_paths: Path, stop_event: asyncio.Event, **_: object) -> AsyncIterator[set]:
            yield {(Change.modified, str(app_file))}
            await stop_event.wait()

        monkeypatch.setattr(file_watcher_module, "awatch", awatch)
        monkeypatch.setattr(file_watcher_module, "RESAVE_CHECK_SECONDS", 0.05)
        watcher.hassette.config.file_watcher.watch_files = True

    async def serve_until(self, watcher: FileWatcherService, on_event: Callable[[int], None]) -> list[frozenset[Path]]:
        """Serve until ``on_event``, called with the number of events so far, sets the shutdown event."""
        reported: list[frozenset[Path]] = []

        async def send_event(event: AnyEvent) -> None:
            assert isinstance(event, HassetteFileWatcherEvent)
            reported.append(event.payload.data.changed_file_paths)
            on_event(len(reported))

        watcher.hassette.send_event = send_event
        async with asyncio.timeout(HANG_GUARD_TIMEOUT_SECONDS):
            await watcher.serve()
        return reported

    async def test_a_save_in_the_same_second_as_the_reported_one_is_reported(
        self, watcher: FileWatcherService, app_file: Path
    ) -> None:
        def on_event(count: int) -> None:
            if count == 2:
                watcher.shutdown_event.set()
                return
            saved = app_file.stat().st_mtime_ns
            app_file.write_text("VALUE = 2\n")
            os.utime(app_file, ns=(saved + 1_000_000, saved + 1_000_000))

        reported = await self.serve_until(watcher, on_event)

        assert reported == [frozenset({app_file})] * 2

    async def test_a_file_left_alone_is_reported_once(self, watcher: FileWatcherService, app_file: Path) -> None:
        asyncio.get_running_loop().call_later(0.5, watcher.shutdown_event.set)

        reported = await self.serve_until(watcher, lambda _count: None)

        assert reported == [frozenset({app_file})]

    async def test_shutdown_does_not_wait_for_the_second_look(
        self, watcher: FileWatcherService, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(file_watcher_module, "RESAVE_CHECK_SECONDS", 3600)

        reported = await self.serve_until(watcher, lambda _count: watcher.shutdown_event.set())

        assert len(reported) == 1
