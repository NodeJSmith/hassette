import asyncio
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path
from typing import ClassVar

from hassette_wire import LogLevel
from watchfiles import awatch

from hassette.events.hassette import HassetteFileWatcherEvent
from hassette.resources.lifecycle import mark_ready
from hassette.resources.service import Service

DEBOUNCE_MILLISECONDS = 3000
"""Longest the watcher keeps grouping changes into one event, from the first poll that saw a change."""
STEP_MILLISECONDS = 500
"""Poll period. The watcher emits once a poll finds no newly changed path, which doesn't require quiet:
repeated writes to one already-seen file count as no new change."""
RESAVE_CHECK_SECONDS = 1.0
"""How long after an event to look at its files again. watchfiles' polling (its default on WSL) compares
modification times in whole seconds, so it never reports a save made in the same second as the one it last saw
(https://github.com/samuelcolvin/watchfiles/issues/319). By then that second has passed."""

type FileStamp = tuple[int, int, int]
"""A file's modification time in nanoseconds, size and inode."""


class FileWatcherService(Service):
    """Background task to watch for file changes and reload apps."""

    required: ClassVar[bool] = False

    @property
    def config_log_level(self) -> LogLevel:
        """Return the configured ``logging.file_watcher`` log level."""
        return self.hassette.config.logging.file_watcher

    async def before_initialize(self) -> None:
        """Wait until the database and session are ready before the watcher initializes."""
        await self.hassette.ready_event.wait()

    async def on_initialize(self) -> None:
        """Mark the service ready right away when file watching is disabled in config.

        When watching is enabled, readiness is deferred to ``serve()`` once the watch starts.
        """
        if not self.hassette.config.file_watcher.watch_files:
            mark_ready(self, reason="File watching disabled")

    async def serve(self) -> None:
        """Watch app directories for changes and trigger reloads."""
        if not self.hassette.config.file_watcher.watch_files:
            self.logger.warning("File watching is disabled due to configuration")
            await self.shutdown_event.wait()
            return

        paths = self.hassette.config.get_watchable_files()

        self.logger.debug("Watching app directories for changes: %s", ", ".join(str(p) for p in paths))
        mark_ready(self, reason="File watcher started")

        async for changes in awatch(
            *paths,
            stop_event=self.shutdown_event,
            step=STEP_MILLISECONDS,
            debounce=DEBOUNCE_MILLISECONDS,
        ):
            if self.shutdown_event.is_set():
                break

            # Stamped before the event goes out, so a save made while apps are reading the files counts as a new one.
            stamps = await asyncio.to_thread(stamp_files, {path for _, path in changes})
            await self.report(stamps)

            with suppress(TimeoutError):
                await asyncio.wait_for(self.shutdown_event.wait(), timeout=RESAVE_CHECK_SECONDS)
                break
            current = await asyncio.to_thread(stamp_files, stamps)
            # A save the watcher also saw is reported here and again in its next batch, which costs one extra pass.
            resaved = [path for path in stamps if current[path] != stamps[path]]
            await self.report(resaved)

    async def report(self, raw_paths: Iterable[str]) -> None:
        """Send one event for the changed files, or nothing when there are none."""
        all_changed_paths = await asyncio.to_thread(collapse_changed_paths, raw_paths)
        if all_changed_paths:
            self.logger.debug("Detected changes in %s", all_changed_paths)
            await self.hassette.send_event(HassetteFileWatcherEvent.from_paths(changed_file_paths=all_changed_paths))


def stamp_files(raw_paths: Iterable[str]) -> dict[str, FileStamp | None]:
    """Return what identifies each file's current contents, or ``None`` for one that can't be read."""
    stamps: dict[str, FileStamp | None] = {}
    for raw_path in raw_paths:
        try:
            stat = Path(raw_path).stat()
        except OSError:
            stamps[raw_path] = None
        else:
            stamps[raw_path] = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    return stamps


def collapse_changed_paths(raw_paths: Iterable[str]) -> set[Path]:
    """Resolve each changed path, skipping one already seen or whose parent directory was already seen."""
    all_changed_paths: set[Path] = set()
    for raw_path in raw_paths:
        changed_path = Path(raw_path).resolve()
        if changed_path in all_changed_paths:
            continue
        if changed_path.parent in all_changed_paths:
            continue

        all_changed_paths.add(changed_path)
    return all_changed_paths
