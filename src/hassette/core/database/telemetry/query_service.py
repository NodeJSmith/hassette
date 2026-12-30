"""TelemetryQueryService: historical telemetry queries backed by DatabaseService."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any, ClassVar

import aiosqlite
from hassette_wire import LogLevel

from hassette.core.database.service import DatabaseService
from hassette.core.database.telemetry.blocking_queries import BlockingQueriesMixin
from hassette.core.database.telemetry.call_queries import CallQueriesMixin
from hassette.core.database.telemetry.counter_queries import CounterQueriesMixin
from hassette.core.database.telemetry.diagnostics_queries import DiagnosticsQueriesMixin
from hassette.core.database.telemetry.execution_queries import ExecutionQueriesMixin
from hassette.core.database.telemetry.helpers import STORAGE_ERRORS, fetch_all_as_dicts, row_to_dict, run_read_cleanup
from hassette.core.database.telemetry.log_queries import LogQueriesMixin
from hassette.core.database.telemetry.registration_queries import RegistrationQueriesMixin
from hassette.core.database.telemetry.summary_queries import SummaryQueriesMixin
from hassette.core.database.telemetry.timeline_queries import TimelineQueriesMixin
from hassette.exceptions import TelemetryUnavailableError
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready

if TYPE_CHECKING:
    from hassette import Hassette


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
        # Keeps two _read_summary_snapshot calls from opening BEGIN DEFERRED on the shared read connection at
        # once, since SQLite can't nest transactions. Single-query reads through execute() don't take it.
        self._snapshot_lock = asyncio.Lock()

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
    async def execute(self, query: str, params: dict[str, Any] | None = None) -> AsyncIterator[aiosqlite.Cursor]:
        """Execute a query with a read timeout, translating storage errors to TelemetryUnavailableError.

        The translation `except` wraps the `yield`, so a storage-tuple exception raised by the
        caller's `async with self.execute(...) as cursor:` body (e.g. from `cursor.fetchall()`) is
        also translated — which is exactly what the degradation contract needs for the fetch path.
        Invariant: keep the caller block to DB I/O only (fetch into a local, then transform/validate
        *outside* the block). Application logic that may raise a non-DB `ValueError` belongs outside,
        so it surfaces as a 500 rather than being mistaken for a closed-connection storage error.
        """
        try:
            async with asyncio.timeout(self.hassette.config.database.read_timeout_seconds) as deadline:
                cursor = await self._db.execute(query, params)
                try:
                    yield cursor
                finally:
                    await run_read_cleanup(cursor.close(), deadline)
        except STORAGE_ERRORS as exc:
            raise TelemetryUnavailableError(str(exc)) from exc

    async def check_health(self) -> None:
        """Verify the database connection is alive."""
        async with self.execute("SELECT 1") as cursor:
            await cursor.fetchone()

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
