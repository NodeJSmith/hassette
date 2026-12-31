"""TelemetryQueryService: historical telemetry queries backed by DatabaseService."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any, ClassVar

import aiosqlite
from hassette_wire import LogLevel

from hassette.core.database.service import DatabaseService
from hassette.core.database.sql import STORAGE_ERRORS
from hassette.core.database.telemetry.blocking_queries import BlockingQueriesMixin
from hassette.core.database.telemetry.call_queries import CallQueriesMixin
from hassette.core.database.telemetry.counter_queries import CounterQueriesMixin
from hassette.core.database.telemetry.diagnostics_queries import DiagnosticsQueriesMixin
from hassette.core.database.telemetry.execution_queries import ExecutionQueriesMixin
from hassette.core.database.telemetry.helpers import fetch_all_as_dicts, row_to_dict, run_read_cleanup
from hassette.core.database.telemetry.log_queries import LogQueriesMixin
from hassette.core.database.telemetry.registration_queries import RegistrationQueriesMixin
from hassette.core.database.telemetry.summary_queries import SummaryQueriesMixin
from hassette.core.database.telemetry.timeline_queries import TimelineQueriesMixin
from hassette.exceptions import TelemetryUnavailableError
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready

if TYPE_CHECKING:
    from hassette import Hassette

TURN_WAIT_MULTIPLIER = 3
"""How long a read waits its turn before giving up, as a multiple of ``read_timeout_seconds``: long enough to outlast a
couple of reads that each hit their limit, and short enough that a page behind a pile-up gets an error."""


class TelemetryQueryService(
    BlockingQueriesMixin,
    CallQueriesMixin,
    CounterQueriesMixin,
    DiagnosticsQueriesMixin,
    ExecutionQueriesMixin,
    LogQueriesMixin,
    RegistrationQueriesMixin,
    SummaryQueriesMixin,
    TimelineQueriesMixin,
    Resource,
):
    """Serves historical telemetry data from the SQLite database.

    The query methods come from the query mixins and execute real SQL against
    the dedicated read connection. All methods are async and must be awaited.
    """

    depends_on: ClassVar[list[type[Resource]]] = [DatabaseService]

    def __init__(self, hassette: "Hassette", *, parent: Resource | None = None) -> None:
        super().__init__(hassette, parent=parent)
        self._read_lock = asyncio.Lock()
        """Held for one read at a time; see ``read_turn``."""

    @property
    def config_log_level(self) -> LogLevel:
        """Log level for this service, shared with the web API via ``logging.web_api`` in the config."""
        return self.hassette.config.logging.web_api

    async def on_initialize(self) -> None:
        """Verify the read connection uses WAL journal mode, then mark the service ready.

        Marks ready immediately without touching the database when the web API is disabled.

        Raises:
            RuntimeError: If the read connection is not in WAL mode, since multi-query
                snapshot reads depend on it.
        """
        if not self.hassette.config.web_api.run:
            mark_ready(self, reason="Web API disabled")
            return

        # DatabaseService is guaranteed ready by depends_on auto-wait.

        async with self._db.execute("PRAGMA journal_mode") as cursor:
            row = await cursor.fetchone()
            mode = row[0] if row else "unknown"
        if mode != "wal":
            raise RuntimeError(
                f"TelemetryQueryService requires WAL journal mode on the read connection, "
                f"got {mode!r}. Snapshot isolation for multi-query reads is not guaranteed."
            )

        mark_ready(self, reason="TelemetryQueryService initialized")

    @property
    def _db(self) -> aiosqlite.Connection:
        """Return the dedicated read-only database connection from DatabaseService."""
        return self.hassette.database_service.read_db

    @contextlib.asynccontextmanager
    async def read_turn(self) -> AsyncIterator[asyncio.Timeout]:
        """Wait for the read connection, then hold it for one read, yielding the read's deadline.

        The connection runs one statement at a time anyway. Taking turns means a read's time limit starts when it
        does, and that the statement running when it gives up is its own, which ``open_cursor`` interrupts.
        Not reentrant: a read that starts another inside its turn waits for itself.

        Raises:
            TelemetryUnavailableError: The wait or the read took too long, or storage failed.
        """
        limit = self.hassette.config.database.read_timeout_seconds
        try:
            try:
                async with asyncio.timeout(limit * TURN_WAIT_MULTIPLIER):
                    await self._read_lock.acquire()
            except TimeoutError as exc:
                raise TimeoutError("other reads kept the database busy") from exc
            try:
                async with asyncio.timeout(limit) as deadline:
                    yield deadline
            finally:
                self._read_lock.release()
        except STORAGE_ERRORS as exc:
            raise TelemetryUnavailableError(str(exc)) from exc

    @contextlib.asynccontextmanager
    async def open_cursor(
        self, query: str, params: dict[str, Any] | None, deadline: asyncio.Timeout
    ) -> AsyncIterator[aiosqlite.Cursor]:
        """Run one statement of the read whose turn it is, stopping it if the read is cancelled or times out."""
        cursor: aiosqlite.Cursor | None = None
        try:
            # Opened before the statement runs, so there's always a cursor to close: cancelling as the first row arrives
            # would otherwise leave it open, and an open statement keeps an interrupt in force for every later read.
            cursor = await self._db.cursor()
            await cursor.execute(query, params)
            yield cursor
        except asyncio.CancelledError:
            # Cancelling the await doesn't stop a statement already running on the connection's thread.
            with contextlib.suppress(*STORAGE_ERRORS):
                await self._db.interrupt()
            raise
        finally:
            if cursor is not None:
                await run_read_cleanup(cursor.close(), deadline)

    @contextlib.asynccontextmanager
    async def execute(self, query: str, params: dict[str, Any] | None = None) -> AsyncIterator[aiosqlite.Cursor]:
        """Execute a query in a turn of its own, translating storage errors to TelemetryUnavailableError.

        `read_turn`'s translation wraps this `yield`, so a storage-tuple exception raised by the
        caller's `async with self.execute(...) as cursor:` body (e.g. from `cursor.fetchall()`) is
        also translated — which is exactly what the degradation contract needs for the fetch path.
        Invariant: keep the caller block to DB I/O only (fetch into a local, then transform/validate
        *outside* the block). Application logic that may raise a non-DB `ValueError` belongs outside,
        so it surfaces as a 500 rather than being mistaken for a closed-connection storage error.
        """
        async with self.read_turn() as deadline, self.open_cursor(query, params, deadline) as cursor:
            yield cursor

    async def check_health(self) -> None:
        """Verify the database file can be read, without waiting for the reads in progress.

        Raises:
            TelemetryUnavailableError: The file couldn't be read, or not within the read time limit.
        """
        try:
            async with asyncio.timeout(self.hassette.config.database.read_timeout_seconds):
                await self.hassette.database_service.check_readable()
        except STORAGE_ERRORS as exc:
            raise TelemetryUnavailableError(str(exc)) from exc

    async def get_all_app_manifests(self) -> list[dict[str, Any]]:
        """Return every persisted app manifest row.

        Returns:
            A list of dicts, one per ``app_manifests`` row.
        """
        return await fetch_all_as_dicts(self.execute("SELECT * FROM app_manifests"))

    async def get_app_manifest(self, app_key: str) -> dict[str, Any] | None:
        """Return the persisted manifest row for a single app.

        Args:
            app_key: The app key to look up.

        Returns:
            A dict of the matching row, or ``None`` if no manifest exists for ``app_key``.
        """
        async with self.execute("SELECT * FROM app_manifests WHERE app_key = :app_key", {"app_key": app_key}) as cursor:
            row = await cursor.fetchone()
        return row_to_dict(row) if row is not None else None
