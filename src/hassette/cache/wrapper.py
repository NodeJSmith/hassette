"""Async cache backed by ``aiosqlite``, using a read/write connection pair in WAL mode."""

import contextlib
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar, cast, overload

import aiosqlite

from hassette.cache._helpers import (
    DESERIALIZE_FAILED,
    MISSING,
    SCHEMA_DDL,
    SUPPORTED_SCHEMA_VERSION,
    WRITE_PRAGMAS,
    deserialize,
    log_checkpoint_outcome,
    resolve_ttl,
    serialize,
    validate_key,
)
from hassette.cache.sync import SyncCache
from hassette.exceptions import StoreRefusedError
from hassette.utils.aiosqlite_utils import (
    CHECKPOINT_TRUNCATE_SQL,
    SQLITE_BUSY_TIMEOUT_MS,
    close_connection_pair,
    connect_daemon,
    stop_connection_sync,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

NOT_INITIALIZED_MSG = "AsyncCache is not initialized -- call initialize() first"

PRIMARY_CODE_MASK = 0xFF
"""SQLite extended result codes carry the primary code in their low 8 bits."""

CORRUPTION_CODES = frozenset({sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})
"""Primary SQLite result codes that mean the file itself is damaged or not a database.

Every other code (BUSY, LOCKED, FULL, IOERR, CANTOPEN, READONLY, PERM) means a healthy file couldn't be used right
now, so it propagates as an ordinary error rather than a refusal that calls the file corrupt.
"""


def is_corruption(exc: sqlite3.Error) -> bool:
    """Return True if SQLite reported *exc* with a corruption result code.

    Masks the extended code down to its primary code, so ``SQLITE_CORRUPT_INDEX`` and its siblings count too. An error
    SQLite didn't raise has no ``sqlite_errorcode`` and never counts.
    """
    code = getattr(exc, "sqlite_errorcode", None)
    return code is not None and (code & PRIMARY_CODE_MASK) in CORRUPTION_CODES


class AsyncCache:
    """Primary async cache implementation.

    A plain class (not a ``Resource``) -- ``App`` creates it and manages its lifecycle
    explicitly via ``initialize()``/``close()``. Uses two ``aiosqlite`` connections (a
    read/write pair) in WAL mode, matching the pattern in ``database_service.py``.
    """

    CONN_ATTRS = ("_write", "_read")
    """Connection attributes, in the order both teardown paths close them.

    Named once so a rename cannot leave one of the two reflection-based loops behind.
    """

    def __init__(self, db_path: Path, default_ttl: int | None = None) -> None:
        self.db_path = db_path
        self.default_ttl = default_ttl
        self._write: aiosqlite.Connection | None = None
        self._read: aiosqlite.Connection | None = None
        self._sync: SyncCache | None = None

    @property
    def sync(self) -> SyncCache:
        """Synchronous facade pointing at the same database file. Set by ``initialize()``."""
        if self._sync is None:
            raise RuntimeError(NOT_INITIALIZED_MSG)
        return self._sync

    @property
    def _write_conn(self) -> aiosqlite.Connection:
        if self._write is None:
            raise RuntimeError(NOT_INITIALIZED_MSG)
        return self._write

    @property
    def _read_conn(self) -> aiosqlite.Connection:
        if self._read is None:
            raise RuntimeError(NOT_INITIALIZED_MSG)
        return self._read

    async def initialize(self) -> None:
        """Check the file, then open both connections and create the schema.

        The checks run first, on the write connection, before anything writes to the file: the file's
        ``user_version``, then a one-row read of ``cache_entries`` when the table exists. A file newer than
        ``SUPPORTED_SCHEMA_VERSION``, or one SQLite reports as corrupt (see :func:`is_corruption`), raises
        :class:`~hassette.exceptions.StoreRefusedError` and is left in place: never deleted, moved or recreated, and no
        tables or rows are written to it. A corruption code from the pragmas or the DDL, after the checks passed, is
        refused the same way, though ``journal_mode`` may already have been set by then. Closing the write connection
        lets SQLite checkpoint a leftover ``-wal`` into the file. Any other failure (a locked file, a full disk, a
        permissions problem) propagates unchanged.

        On any failure both connections are closed before the error propagates, so ``_write``/``_read`` are ``None``
        afterwards. Close errors are suppressed there: a connection already known to be broken failing to close is
        not actionable, ``_close_connections()`` logs it itself, and propagating it would replace the error that
        explains why the open failed.
        """
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            await self._setup()
        except Exception as exc:
            with contextlib.suppress(Exception):
                await self._close_connections()
            if isinstance(exc, sqlite3.Error) and is_corruption(exc):
                raise StoreRefusedError(self.db_path, "corrupt") from exc
            raise

        self._sync = SyncCache(self.db_path, self.default_ttl)

    async def _setup(self) -> None:
        """Run ``initialize()``'s steps: open the write connection, check the file, configure it, open the reader."""
        self._write = await connect_daemon(self.db_path, isolation_level=None, timeout=SQLITE_BUSY_TIMEOUT_MS / 1000)
        self._write.row_factory = aiosqlite.Row
        await self._check_file()
        for pragma in WRITE_PRAGMAS:
            await self._write.execute(pragma)
        for statement in SCHEMA_DDL:
            await self._write.execute(statement)

        self._read = await connect_daemon(self.db_path, isolation_level=None, timeout=SQLITE_BUSY_TIMEOUT_MS / 1000)
        self._read.row_factory = aiosqlite.Row
        await self._read.execute("PRAGMA query_only = ON")
        await self._read.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")

    async def _check_file(self) -> None:
        """Refuse a file newer than this code, and read enough of it that a damaged header or schema raises now.

        Reads only. A garbage file fails the first read with ``SQLITE_NOTADB`` and a damaged schema page fails the
        ``sqlite_master`` lookup with ``SQLITE_CORRUPT``. Damage deeper in the table isn't caught here: it surfaces as
        an error on the ``get``/``set`` that reaches it.

        A read that fails propagates as the raw ``sqlite3.Error``; ``initialize()`` turns a corruption code into the
        ``"corrupt"`` refusal.

        Raises:
            StoreRefusedError: The file's ``user_version`` is above ``SUPPORTED_SCHEMA_VERSION`` (``"too_new"``).
            sqlite3.Error: A read failed; ``initialize()`` classifies it.
        """
        conn = self._write_conn
        async with conn.execute("PRAGMA user_version") as cursor:
            row = await cursor.fetchone()
        found = row[0] if row is not None else 0
        if found > SUPPORTED_SCHEMA_VERSION:
            raise StoreRefusedError(self.db_path, "too_new", found=found, supported=SUPPORTED_SCHEMA_VERSION)

        async with conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'cache_entries'"
        ) as cursor:
            has_table = await cursor.fetchone() is not None
        if has_table:
            async with conn.execute("SELECT 1 FROM cache_entries LIMIT 1") as cursor:
                await cursor.fetchone()

    async def _close_connections(self) -> None:
        """Close both connections, attempting each even if the other fails.

        Propagates the first close failure rather than swallowing it: ``App.cleanup()`` relies on
        that to distinguish a clean close from one that left a connection or background thread in
        an unknown state, so ``_run_post_hook_shutdown_stage()`` records a ``FAILED`` shutdown
        outcome instead of ``DONE`` for a cache that never confirmed it closed. See
        ``close_connection_pair()`` for the close and cancellation mechanics.
        """
        await close_connection_pair(self, self.CONN_ATTRS, logger)

    async def _delete_stale(self, key: str, value_blob: bytes, expires_at: float | None) -> None:
        """Delete a cache row only if it is still the exact row this reader observed.

        Prevents a concurrent writer's fresh value from being removed when this
        reader observes a stale or corrupt entry. Matching on ``expires_at`` as well as
        the blob matters because a rewrite of the same value pickles to identical bytes;
        every ``set()`` writes a new ``expires_at``, so the pair identifies the row.
        """
        await self._write_conn.execute(
            "DELETE FROM cache_entries WHERE key = ? AND value = ? AND expires_at IS ?",
            (key, value_blob, expires_at),
        )

    # dup-ignore-start: @overloads and user-facing docstring must repeat on each cache class
    @overload
    async def get(self, key: str, default: None = None) -> Any | None: ...
    @overload
    async def get(self, key: str, default: T) -> T: ...
    async def get(self, key: str, default: T | None = None) -> T | None:
        """Return the cached value for *key*, or *default* if missing or expired.

        A non-``None`` *default* types the result as the default's type. That type is
        the caller's assertion about what *key* holds: a stored value, including a
        stored ``None``, is returned as-is regardless of *default*.
        """
        # dup-ignore-end
        validate_key(key)
        async with self._read_conn.execute(
            "SELECT value, expires_at FROM cache_entries WHERE key = ?", (key,)
        ) as cursor:
            row = await cursor.fetchone()

        if row is None:
            return default

        value_blob, expires_at = row
        if expires_at is not None and expires_at < time.time():
            await self._delete_stale(key, value_blob, expires_at)
            return default

        result = deserialize(value_blob, key)
        if result is DESERIALIZE_FAILED:
            await self._delete_stale(key, value_blob, expires_at)
            return default
        # deserialize() returns the unpickled value untyped (object) since the cache layer
        # never validates what callers stored -- trust the caller's T at this boundary.
        return cast("T", result)

    async def set(self, key: str, value: object, ttl: int | None = None) -> None:
        """Store *value* under *key*.

        ``ttl=None`` falls back to ``self.default_ttl``. ``ttl=0`` deletes any existing
        entry and does not store the new value.
        """
        validate_key(key)
        resolved_ttl = resolve_ttl(ttl, self.default_ttl)
        if resolved_ttl == 0:
            await self.delete(key)
            return

        expires_at = time.time() + resolved_ttl if resolved_ttl is not None else None
        blob = serialize(value)
        await self._write_conn.execute(
            "INSERT INTO cache_entries (key, value, expires_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, expires_at = excluded.expires_at",
            (key, blob, expires_at),
        )

    async def delete(self, key: str) -> None:
        """Delete the entry at *key*, if any."""
        validate_key(key)
        await self._write_conn.execute("DELETE FROM cache_entries WHERE key = ?", (key,))

    async def get_or_set(self, key: str, creator: Callable[[], Awaitable[T]], ttl: int | None = None) -> T:
        """Return the cached value for *key*, computing and storing it via *creator* on miss."""
        cached = await self.get(key, default=cast("T", MISSING))
        if cached is not MISSING:
            return cached
        value = await creator()
        await self.set(key, value, ttl=ttl)
        return value

    async def clear(self) -> None:
        """Delete all entries, then ``VACUUM`` and truncate the WAL so the file shrinks.

        The vacuum works whatever the file's ``auto_vacuum`` mode. The WAL truncation is best-effort:
        a blocked or failed checkpoint is logged, not raised, since the entries are already gone.
        """
        await self._write_conn.execute("DELETE FROM cache_entries")
        await self._write_conn.execute("VACUUM")  # needs autocommit: cannot run inside a transaction
        try:
            async with self._write_conn.execute(CHECKPOINT_TRUNCATE_SQL) as cursor:
                row = await cursor.fetchone()
        except sqlite3.Error:
            logger.exception("Cache clear: WAL checkpoint failed")
        else:
            log_checkpoint_outcome(row)

    async def invalidate(self, *keys: str) -> None:
        """Delete all listed keys in one operation."""
        if not keys:
            return
        for key in keys:
            validate_key(key)
        placeholders = ",".join("?" for _ in keys)
        # placeholders is a fixed count of literal "?" characters, not user input -- not an injection vector.
        await self._write_conn.execute(f"DELETE FROM cache_entries WHERE key IN ({placeholders})", keys)  # noqa: S608

    async def close(self) -> None:
        """Close both ``aiosqlite`` connections.

        Attempts both even if one fails; logs and raises the first close error encountered, if any.
        """
        await self._close_connections()

    def force_close(self) -> None:
        """Synchronously stop both connections' background threads without the async close protocol.

        Used by ``App._force_terminal()``, which cannot ``await`` anything. See
        ``stop_connection_sync()`` for why this is safe to call from a force-terminal path.
        """
        for attr in self.CONN_ATTRS:
            stop_connection_sync(getattr(self, attr))
            setattr(self, attr, None)
