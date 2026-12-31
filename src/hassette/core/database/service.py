import asyncio
import contextlib
import sqlite3
import time
import typing
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import aiosqlite
from hassette_wire import LogLevel

from hassette.config.database_models import DatabaseConfig
from hassette.config.models import SHUTDOWN_DRAIN_TIMEOUT_SECONDS
from hassette.core.database.failsafe import DatabaseSizeFailsafeMixin
from hassette.core.database.migration_runner import (
    MigrationError,
    collect_migrations,
    read_user_version,
    run_migrations,
)
from hassette.core.database.retention import DatabaseRetentionMixin
from hassette.core.database.sql import STORAGE_ERRORS, safe_rollback, write_transaction
from hassette.core.database.telemetry.insert_params import build_insert_sql
from hassette.core.database.write_queue import WriteQueue
from hassette.exceptions import WriteQueueUnavailableError
from hassette.pipeline_counters import PipelineCounter
from hassette.resources.lifecycle import mark_not_ready, mark_ready
from hassette.resources.service import Service
from hassette.resources.shutdown_deadline import clamp_to_shutdown_deadline
from hassette.utils.aiosqlite_utils import (
    SQLITE_BUSY_TIMEOUT_MS,
    SQLITE_BUSY_TIMEOUT_SECONDS,
    close_connection_pair,
    connect_daemon,
    delete_db_files,
    execute_pragma_waiting,
    is_corruption,
    move_db_files,
    read_only_uri,
    stop_connection_sync,
)

if typing.TYPE_CHECKING:
    from hassette import Hassette
    from hassette.resources.base import Resource

# Maximum seconds update_heartbeat() waits for its write to be queued and executed.
# A wedged write worker stops draining the queue without ever raising, so an unbounded
# await would park serve() forever and never reach its failure-count escalation.
# Sized between the two clocks it sits between: comfortably above SQLITE_BUSY_TIMEOUT_MS (5s), so a
# healthy write merely blocked on the SQLite lock is never mistaken for a wedge, and under the
# default heartbeat interval (DatabaseConfig.heartbeat_interval_seconds), so a timed-out attempt
# cannot overlap the next tick.
_HEARTBEAT_WRITE_TIMEOUT_SECONDS = 20

_STARTUP_CLEANUP_BUDGET_FRACTION = 0.5
"""Share of ``startup_timeout_seconds`` the startup cleanup catch-up may spend before it yields
to the periodic cleanup loop, leaving the rest of the readiness budget for the remaining startup."""

LOG_RECORD_COLUMNS = (
    "seq",
    "timestamp",
    "level",
    "logger_name",
    "func_name",
    "file_name",
    "lineno",
    "message",
    "exc_info",
    "stack",
    "app_key",
    "instance_name",
    "execution_id",
    "author",
)
"""log_records table columns (excluding the autoincrement id). Public so `scripts/seed_db.py`
can import the single source of truth instead of hand-keeping a duplicate tuple."""

SET_ASIDE_SUFFIX = ".set-aside"
"""Added to the database's file name for the one copy kept of a file that couldn't be used."""

_LOG_INSERT_SQL = build_insert_sql("log_records", LOG_RECORD_COLUMNS)


class DatabaseService(DatabaseRetentionMixin, DatabaseSizeFailsafeMixin, Service):
    """Manages the SQLite database for operational telemetry.

    Handles PRAGMA user_version migrations, heartbeat updates, the write queue, retention
    cleanup of old execution records, and the database size failsafe.
    """

    required: ClassVar[bool] = True

    shutdown_hook_timeout_applies: ClassVar[bool] = False
    """A foundation service: the root's foundation stage bounds its shutdown, and its drain has a fixed cap."""

    _db: aiosqlite.Connection | None
    """The aiosqlite write connection, set during on_initialize."""

    _read_db: aiosqlite.Connection | None
    """Dedicated read-only connection for TelemetryQueryService. Opened on a separate
    WAL snapshot so reads never block the write worker."""

    CONN_ATTRS = ("_read_db", "_db")
    """Connection attributes, in the order both teardown paths close them.

    Read first so the write connection closes last and performs the WAL checkpoint. Named once so
    a rename cannot leave one of the two reflection-based loops behind.
    """

    _db_path: Path
    """Resolved path to the SQLite database file."""

    _consecutive_heartbeat_failures: int
    """Counter for consecutive heartbeat failures; triggers RuntimeError after threshold."""

    _progress_at_last_heartbeat: int | None
    """``write_queue.progress_count`` when the previous heartbeat attempt finished, or None before the first
    attempt of this lifecycle. A failed attempt only counts a strike when the count hasn't moved since."""

    write_queue: WriteQueue
    """Serializes every write to ``hassette.db``. Retention and size-failsafe batches that commit count as its
    progress too (``WriteQueue.record_progress()``)."""

    _consecutive_size_triggers: int
    """Counter for consecutive size failsafe triggers; logged as a warning."""

    _consecutive_exhaustion_triggers: int
    """Counter for consecutive size failsafe runs that drained every retention tier and left
    the database still over the configured size limit; logged as a warning."""

    _consecutive_parent_guard_skips: int
    """Counter for consecutive retention cycles that skipped parent-guard deletes because a
    retention target failed or was incomplete; escalated to an error past a threshold."""

    def __init__(self, hassette: "Hassette", *, parent: "Resource | None" = None) -> None:
        super().__init__(hassette, parent=parent)
        self._db = None
        self._read_db = None
        self._db_path = Path()
        self._consecutive_heartbeat_failures = 0
        self._progress_at_last_heartbeat = None
        self._consecutive_size_triggers = 0
        self._consecutive_exhaustion_triggers = 0
        self._consecutive_parent_guard_skips = 0
        self.write_queue = WriteQueue(self, "DatabaseService")

    @property
    def config_log_level(self) -> LogLevel:
        """Log level for this service, read from ``logging.database_service`` in the config."""
        return self.hassette.config.logging.database_service

    @property
    def is_db_ready(self) -> bool:
        """Whether the write database connection is open and usable."""
        return self._db is not None

    @property
    def db(self) -> aiosqlite.Connection:
        """Return the active write database connection.

        Raises:
            RuntimeError: If the database connection is not initialized.
        """
        if self._db is None:
            raise RuntimeError("Database connection is not initialized")
        return self._db

    @property
    def read_db(self) -> aiosqlite.Connection:
        """Return the dedicated read-only database connection.

        Uses a separate WAL snapshot so reads never block the write worker. Once pages are being served, read
        through ``TelemetryQueryService.execute()``: a read there that gives up interrupts whatever this connection
        is running.

        Raises:
            RuntimeError: If the read connection is not initialized.
        """
        if self._read_db is None:
            raise RuntimeError("Read database connection is not initialized")
        return self._read_db

    async def check_readable(self) -> None:
        """Read a row of history from the file, on a connection opened for the purpose.

        ``read_db`` can't answer this: it may be busy with a long query, and it can answer from pages it already
        holds after the file itself has gone bad.

        Raises:
            sqlite3.Error: The file is missing, unreadable or not a database.
        """
        conn = await connect_daemon(read_only_uri(self._db_path), uri=True, timeout=SQLITE_BUSY_TIMEOUT_SECONDS)
        try:
            async with conn.execute("SELECT 1 FROM executions LIMIT 1") as cursor:
                await cursor.fetchone()
        except BaseException:
            # Unlike close(), doesn't wait for a read that may be stuck.
            conn.stop()
            raise
        await conn.close()

    async def submit(self, coro: Coroutine[Any, Any, Any]) -> Any:
        """Run ``coro`` as one write to ``hassette.db`` and return its result; see ``WriteQueue.submit()``.

        Raises:
            WriteQueueUnavailableError: Called before ``on_initialize()`` or after shutdown.
            TimeoutError: The write never started within ``write_submit_timeout_seconds``.
            Exception: Whatever exception the coroutine raises.
        """
        return await self.write_queue.submit(coro)

    def enqueue(self, coro: Coroutine[Any, Any, Any]) -> bool:
        """Queue ``coro`` as a fire-and-forget write to ``hassette.db``; see ``WriteQueue.enqueue()``.

        Returns:
            True if enqueued, False if dropped due to a full queue.
        """
        return self.write_queue.enqueue(coro)

    def enqueue_never_drop(self, coro: Coroutine[Any, Any, Any]) -> None:
        """Queue ``coro`` as an unawaited, never-dropped write to ``hassette.db``, in issue order.

        See ``WriteQueue.enqueue_never_drop()``.

        Raises:
            WriteQueueUnavailableError: Called before ``on_initialize()`` or after shutdown.
        """
        self.write_queue.enqueue_never_drop(coro)

    def enqueue_if_ready(self, make_coro: Callable[[], Coroutine[Any, Any, Any]]) -> bool:
        """Enqueue ``make_coro()`` if the database and write queue are up; False if dropped.

        Takes a factory rather than a coroutine so nothing is created (and left unawaited)
        when the database is not ready.
        """
        if self._db is None or not self.write_queue.is_open:
            return False
        return self.enqueue(make_coro())

    async def on_initialize(self) -> None:
        """Open the database and start the write queue. A damaged file is set aside, and the open is tried once more."""
        self._consecutive_heartbeat_failures = 0
        self._progress_at_last_heartbeat = None
        self._consecutive_size_triggers = 0
        self._consecutive_exhaustion_triggers = 0
        self._consecutive_parent_guard_skips = 0
        # Cleared up front, not at queue-creation time below: a re-initialization that
        # fails before it gets that far must still report the pre-init cause rather than a
        # stale post-teardown one left over from the previous lifecycle.
        self.write_queue.detached = False
        self._db_path = self.resolve_db_path()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            await self.open_database()
        except (sqlite3.Error, MigrationError) as exc:
            error = exc.__cause__ if isinstance(exc, MigrationError) else exc
            if not isinstance(error, sqlite3.Error) or not is_corruption(error):
                raise
            await self.close_connections()
            await self.set_database_aside(self._db_path, f"is damaged ({error})")
            await self.open_database()

        self.write_queue.start(self.hassette.config.database.write_queue_max)

    async def open_database(self) -> None:
        """Bring the file to the current schema, open both connections on it, and run the startup cleanup."""
        await self.handle_schema_version(self._db_path)

        self.logger.debug("Running database migrations for %s", self._db_path)
        timeout = self.hassette.config.database.migration_timeout_seconds
        try:
            await asyncio.wait_for(asyncio.to_thread(self.run_migrations), timeout=timeout)
        except TimeoutError as exc:
            raise TimeoutError(
                f"Database migrations did not finish within {timeout}s (database.migration_timeout_seconds)"
            ) from exc

        self._db = await connect_daemon(self._db_path, isolation_level=None)
        self._db.row_factory = aiosqlite.Row

        # Open a dedicated read connection on a separate WAL snapshot.
        # This ensures read queries never block the write worker.
        self._read_db = await connect_daemon(self._db_path, isolation_level=None)
        self._read_db.row_factory = aiosqlite.Row
        for pragma in ("query_only = ON", f"busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}"):
            # Closed because a statement left open keeps SQLite's interrupt in force: once one read was
            # interrupted, every later one would fail too.
            cursor = await self._read_db.execute(f"PRAGMA {pragma}")
            await cursor.close()

        await self.set_pragmas()
        # Reads the schema and the start of an executions index, so damage there raises now. Damage anywhere else
        # surfaces on the read or write that reaches it; the startup cleanup below logs it and goes on.
        probe = await self._db.execute("SELECT 1 FROM executions LIMIT 1")
        await probe.fetchone()
        await probe.close()
        await self.catch_up_cleanup_at_startup()

    def _force_terminal(self) -> None:
        """Also cancel the untracked database write worker, drain its queue, and close connections.

        The write queue's worker bypasses TaskBucket entirely (see ``WriteQueue.start()``), so
        ``Service._force_terminal()``'s ``TaskBucket.cancel_all_sync()`` never reaches it.
        Without cancelling it here, a force-terminal call from a deadline owner walking away (which skips
        ``on_shutdown()``, the only other place this task is cancelled) leaves the worker
        and its queue/connections running after the process has declared shutdown complete.

        ``WriteQueue.force_close()`` detaches the queue (mirroring ``on_shutdown()``'s drain-and-close
        pattern, minus the graceful ``queue.join()`` this synchronous path can't await) before closing
        the remaining items. Without this, two things go wrong: any coroutine still queued when the
        worker is cancelled is never closed (GC eventually raises "coroutine was never awaited"), and
        ``submit()``/``enqueue()`` only reject once the queue is detached -- leaving it set would let a
        caller enqueue into a queue with a cancelled worker, stalling every ``submit()`` caller for
        its full queue timeout and silently dropping every ``enqueue()``.

        Closing ``_db``/``_read_db`` here (via the same synchronous ``stop_connection_sync()``
        used by ``App._force_terminal()`` for its store) matters for the same reason: this path
        intentionally skips ``on_shutdown()``/``cleanup()`` (see ``Resource._force_terminal()``'s
        docstring) because production assumes force-terminal is nearly always followed by process
        exit. In a long-lived process -- notably the test suite -- a connection left open here
        would otherwise sit until the garbage collector reclaims it, firing an unraisable-exception
        warning attributed to whichever test happens to be running at that moment.
        """
        self.write_queue.force_close()
        for attr in self.CONN_ATTRS:
            stop_connection_sync(getattr(self, attr))
            setattr(self, attr, None)
        super()._force_terminal()

    async def serve(self) -> None:
        """Run the heartbeat, retention, and size failsafe loop until shutdown."""
        mark_ready(self, reason="Database service started")

        # Each task remembers its last attempt, and every pass derives the deadlines from it and the current
        # config. Every wake goes back to the top, so a changed interval in either direction and a shutdown
        # request are all handled by that one derivation. Sleeping until the earliest deadline lets a
        # maintenance interval shorter than the heartbeat interval run on its own cadence.
        start = time.monotonic()
        last_heartbeat = start
        # Seeded as a successful attempt at startup, so each cleanup's first run waits a full interval.
        retention_attempt = CleanupAttempt(attempted_at=start, enqueued=True)
        size_failsafe_attempt = CleanupAttempt(attempted_at=start, enqueued=True)

        while True:
            if self.shutdown_event.is_set():
                mark_not_ready(self, reason="Shutting down")
                return

            config = self.hassette.config.database
            next_heartbeat, next_retention, next_size_failsafe = maintenance_deadlines(
                config, last_heartbeat, retention_attempt, size_failsafe_attempt
            )
            earliest = min(next_heartbeat, next_retention, next_size_failsafe)
            now = time.monotonic()
            if now < earliest:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.shutdown_event.wait(), timeout=earliest - now)
                continue

            if time.monotonic() >= next_heartbeat:
                await self.update_heartbeat()
                last_heartbeat = time.monotonic()

                if self._consecutive_heartbeat_failures >= config.max_consecutive_heartbeat_failures:
                    raise RuntimeError(f"Heartbeat failed {self._consecutive_heartbeat_failures} consecutive times")

            if time.monotonic() >= next_retention:
                enqueued = await self.enqueue_retention_cleanup()
                retention_attempt = CleanupAttempt(attempted_at=time.monotonic(), enqueued=enqueued)

            if time.monotonic() >= next_size_failsafe:
                enqueued = await self.enqueue_size_failsafe()
                size_failsafe_attempt = CleanupAttempt(attempted_at=time.monotonic(), enqueued=enqueued)

    async def on_shutdown(self) -> None:
        """Drain the write queue, cancel the worker, and close the database connections."""
        try:
            await self.write_queue.close(clamp_to_shutdown_deadline(self, SHUTDOWN_DRAIN_TIMEOUT_SECONDS))
        except STORAGE_ERRORS:
            self.logger.exception("Error draining write queue during shutdown")
        finally:
            await self.close_connections()

    async def close_connections(self) -> None:
        """Close both database connections. Idempotent -- safe to call multiple times.

        aiosqlite's worker threads are set to daemon in on_initialize() as a safety net, but this
        method still does a best-effort close to avoid resource warnings and ensure clean WAL
        checkpoints.

        Propagates the first close failure rather than swallowing it: both call sites feed teardown
        accounting that has to tell a clean close from one that left a connection in an unknown
        state -- an escaping exception makes the shutdown outcome ``FAILED``, from ``cleanup()`` and
        ``on_shutdown()`` alike. See
        ``close_connection_pair()`` for the close and cancellation mechanics.
        """
        await close_connection_pair(self, self.CONN_ATTRS, self.logger)

    async def cleanup(self) -> None:
        """Close database connections if on_shutdown was interrupted or never ran."""
        await self.close_connections()
        await super().cleanup()

    def resolve_db_path(self) -> Path:
        """Resolve the database path from config or use default."""
        if self.hassette.config.database.path is not None:
            return self.hassette.config.database.path.resolve()
        return self.hassette.config.data_dir / "hassette.db"

    def get_expected_head_version(self) -> int:
        """Return the highest migration version number from migrations_sql/ (synchronous).

        Scans the migrations_sql/ directory for *.sql files with numeric stems
        and returns the largest version number found.
        """
        sql_files = collect_migrations(None)
        if not sql_files:
            raise RuntimeError("No migration files found in migrations_sql/")
        return max(sql_files)

    def get_current_db_version(self, db_path: Path) -> int:
        """Return PRAGMA user_version from the on-disk DB (synchronous). Returns 0 for fresh databases."""
        return read_user_version(db_path)

    async def handle_schema_version(self, db_path: Path) -> None:
        """Make way for migrations when the file on disk can't be migrated.

        A file from a newer Hassette is set aside, and one with no schema version is deleted. The migrations then
        create a fresh one. Any other file, or none, is left for the migrations.

        Args:
            db_path: Path to the SQLite database file.

        Raises:
            RuntimeError: When the file can't be moved, or its permissions stop it from being deleted.
            sqlite3.Error: When the version can't be read, as with a damaged file.
        """
        if not await asyncio.to_thread(db_path.exists):
            return

        expected_head = await asyncio.to_thread(self.get_expected_head_version)
        current_version = await asyncio.to_thread(self.get_current_db_version, db_path)

        if current_version == expected_head:
            return

        if current_version > expected_head:
            await self.set_database_aside(
                db_path,
                f"was written by a newer Hassette (schema version {current_version}; "
                f"this version reads up to {expected_head})",
            )
            return

        if current_version > 0:
            self.logger.info(
                "Database schema version %d is behind head %d — pending migrations will be applied.",
                current_version,
                expected_head,
            )
            return

        self.logger.warning(
            "Database has no schema version (expected %d) — deleting and recreating it; "
            "any telemetry history in it is lost",
            expected_head,
        )
        try:
            await asyncio.to_thread(delete_db_files, db_path)
        except PermissionError as exc:
            raise RuntimeError(
                f"Cannot delete stale database file {db_path}: {exc}. Please remove it manually and restart."
            ) from exc

    async def set_database_aside(self, db_path: Path, reason: str) -> None:
        """Move the database file out of the way, replacing the copy an earlier move left.

        Only for this file: it holds only observed history, which starts over. The stores that hold owned state refuse a
        damaged or newer file and leave it in place.

        Raises:
            RuntimeError: When the file can't be moved.
        """
        target = Path(f"{db_path}{SET_ASIDE_SUFFIX}")
        # Logged first, because cancelling this method doesn't stop a move already running in its thread.
        self.logger.warning(
            "Database %s %s. Moving it to %s and starting a new one, so the run history begins again from now.",
            db_path,
            reason,
            target,
        )
        try:
            await asyncio.to_thread(move_db_files, db_path, target)
        except OSError as exc:
            raise RuntimeError(f"Database {db_path} {reason}, and can't be moved to {target}: {exc}") from exc

    def run_migrations(self) -> None:
        """Run PRAGMA user_version migrations to the latest version (synchronous, called via to_thread).

        auto_vacuum = INCREMENTAL is set by the runner before any tables are created.
        """
        run_migrations(self._db_path)

    async def catch_up_cleanup_at_startup(self) -> None:
        """Run the size failsafe, then retention cleanup, once during on_initialize().

        Runs directly on the write connection, before the write worker starts.
        """
        # Both passes commit per batch, so a re-run after a restart converges without saved
        # progress. They share one budget so a large backlog can't exhaust the readiness timeout
        # wait_for_ready() enforces around on_initialize(). The rollback after an interrupt is
        # unbudgeted, but it waits on at most one batch-bounded statement.
        budget = self.hassette.config.lifecycle.startup_timeout_seconds * _STARTUP_CLEANUP_BUDGET_FRACTION
        try:
            async with asyncio.timeout(budget):
                await self._do_run_size_failsafe()
                await self._do_run_retention_cleanup()
        except TimeoutError:
            # Cancelling the await doesn't stop a statement already running on aiosqlite's worker
            # thread; interrupt it so the rollback isn't queued behind it.
            try:
                await self.db.interrupt()
            except STORAGE_ERRORS:
                self.logger.exception("Interrupting the startup cleanup catch-up statement failed")
            await safe_rollback(self.db, self, "startup cleanup catch-up")
            self.logger.warning(
                "Startup cleanup catch-up exceeded its %.1fs budget; the next cleanup cycle will pick up the rest",
                budget,
            )
        except STORAGE_ERRORS:
            self.logger.exception("Startup cleanup catch-up failed; continuing without cleanup")

    async def set_pragmas(self) -> None:
        """Configure SQLite PRAGMAs for performance and safety."""
        db = self.db
        await execute_pragma_waiting(db, "PRAGMA journal_mode = WAL")
        await db.execute("PRAGMA wal_autocheckpoint = 1000")
        # NORMAL is an intentional performance tradeoff: in WAL mode, the last committed
        # writes before an OS crash (not app crash) may be lost if not yet checkpointed.
        # This is acceptable for operational telemetry — the orphan-session mechanism
        # compensates for session rows but not for individual telemetry records.
        await db.execute("PRAGMA synchronous = NORMAL")
        await db.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
        await db.execute("PRAGMA foreign_keys = ON")
        # auto_vacuum is set by the migration runner before table creation.

    async def update_heartbeat(self) -> None:
        """Await a heartbeat update for the current session.

        Early-return guards run inline; the DB write is awaited via submit()
        so that _consecutive_heartbeat_failures is updated before returning.

        The submit() call is bounded by _HEARTBEAT_WRITE_TIMEOUT_SECONDS. submit()'s own queue
        timeout only covers the wait before the write starts; a worker wedged *inside* a write
        never raises, so without this outer bound serve() would park on submit() forever and
        never reach its failure-count escalation. Either timeout surfaces as the same
        TimeoutError: the queue was backed up past its limit, or the worker is wedged.
        A timeout, or a WriteQueueUnavailableError from submit(), is a failed attempt identically to a
        raised sqlite3.Error/OSError/ValueError. A failed attempt counts a strike only when
        ``write_queue.progress_count`` has not moved since the previous attempt finished (or, on the first
        attempt, since this one started): a worker still committing writes, such as a long batched
        retention pass holding the queue, is busy rather than stuck and must not be failed.

        This method is the only place _consecutive_heartbeat_failures moves, so one attempt
        costs at most one strike. Counting the timeout here and the raise inside the queued
        coroutine would let a single slow-then-failing write consume two of the three,
        failing the service a full heartbeat interval early.
        """
        if self._db is None:
            return
        if not self.write_queue.is_open:
            return
        if self.hassette.try_session_id() is None:
            return
        progress_baseline = self._progress_at_last_heartbeat
        if progress_baseline is None:
            progress_baseline = self.write_queue.progress_count
        try:
            async with asyncio.timeout(_HEARTBEAT_WRITE_TIMEOUT_SECONDS):
                await self.submit(self._do_update_heartbeat())
        except TimeoutError as exc:
            self.record_heartbeat_failure(
                "Heartbeat write timed out — write queue backed up or worker wedged", exc, progress_baseline
            )
        except (*STORAGE_ERRORS, WriteQueueUnavailableError) as exc:
            self.record_heartbeat_failure("Failed to update heartbeat", exc, progress_baseline)
        else:
            if self._consecutive_heartbeat_failures > 0:
                self.logger.info("Heartbeat recovered after %d failure(s)", self._consecutive_heartbeat_failures)
                self._consecutive_heartbeat_failures = 0
        finally:
            self._progress_at_last_heartbeat = self.write_queue.progress_count

    def record_heartbeat_failure(self, message: str, exc: BaseException, progress_baseline: int) -> None:
        """Count a strike for a failed heartbeat attempt unless writes progressed past ``progress_baseline``.

        ``exc`` is the attempt's failure; its traceback is attached to the logged entry either way.
        """
        max_failures = self.hassette.config.database.max_consecutive_heartbeat_failures
        progress = self.write_queue.progress_count - progress_baseline
        if progress > 0:
            self.logger.warning(
                "%s, but %d write(s) completed since the previous attempt; not counted (failures %d/%d)",
                message,
                progress,
                self._consecutive_heartbeat_failures,
                max_failures,
                exc_info=exc,
            )
            return
        self._consecutive_heartbeat_failures += 1
        self.logger.error(
            "%s with no write progress since the previous attempt (failure %d/%d)",
            message,
            self._consecutive_heartbeat_failures,
            max_failures,
            exc_info=exc,
        )

    async def _do_update_heartbeat(self) -> None:
        """Execute the heartbeat DB write; called by the write-queue worker.

        Failures propagate to update_heartbeat() through submit()'s future rather than
        being counted here — see that method for why the count lives in one place.
        """
        session_id = self.hassette.session_id
        now = time.time()
        await self.db.execute(
            "UPDATE sessions SET last_heartbeat_at = ? WHERE id = ?",
            (now, session_id),
        )
        await self.db.commit()
        self.logger.debug("Heartbeat updated for session %d", session_id)

    async def insert_log_records(self, records: list[dict]) -> None:
        """Batch-insert log records into the log_records table.

        Must only be called via enqueue() — never await directly.
        """
        if not records:
            return
        try:
            async with write_transaction(self.db, self, "log record insert"):
                await self.db.executemany(_LOG_INSERT_SQL, records)
        except Exception:  # broad on purpose: counts, then re-raises whatever failed
            self.hassette.pipeline_counters.increment(PipelineCounter.LOG_DB_WRITE_FAILED, len(records))
            raise


@dataclass(frozen=True)
class CleanupAttempt:
    """When a maintenance task last tried to enqueue its cleanup, and whether the enqueue went through."""

    attempted_at: float
    enqueued: bool

    def next_due(self, interval: float, *, retry_interval: float) -> float:
        """Return the monotonic time of the next attempt.

        A successful enqueue waits the full ``interval``. A dropped one retries after
        ``min(interval, retry_interval)``: skipping a whole interval would starve the cleanup
        under the sustained write-queue backlog it exists to relieve.
        """
        delay = interval if self.enqueued else min(interval, retry_interval)
        return self.attempted_at + delay


def maintenance_deadlines(
    config: DatabaseConfig,
    last_heartbeat: float,
    retention_attempt: CleanupAttempt,
    size_failsafe_attempt: CleanupAttempt,
) -> tuple[float, float, float]:
    """Return the monotonic (heartbeat, retention, size failsafe) deadlines under ``config``.

    A dropped cleanup enqueue retries on the heartbeat cadence (see ``CleanupAttempt.next_due``).
    """
    retry = config.heartbeat_interval_seconds
    return (
        last_heartbeat + config.heartbeat_interval_seconds,
        retention_attempt.next_due(config.retention_interval_seconds, retry_interval=retry),
        size_failsafe_attempt.next_due(config.size_failsafe_interval_seconds, retry_interval=retry),
    )
