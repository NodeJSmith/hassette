"""Hand-written synchronous cache facade using stdlib ``sqlite3``.

Not a ``Resource`` -- a plain object owned by :class:`~hassette.cache.wrapper.AsyncCache`,
created during ``AsyncCache.initialize()``. Accessed via ``cache.sync``.

Opens a fresh ``sqlite3`` connection per method call (connect -> execute -> close) --
no shared connection, trivially thread-safe for the multi-worker ``AppSync`` thread
pool. Every public method guards against being called from inside a running event
loop, matching the safety contract of ``ApiSyncFacade``/``BusSyncFacade``/``SchedulerSyncFacade``.
"""

import logging
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar, cast, overload

from hassette.cache._helpers import (
    DESERIALIZE_FAILED,
    MISSING,
    WRITE_PRAGMAS,
    deserialize,
    log_checkpoint_outcome,
    resolve_ttl,
    serialize,
    validate_key,
)
from hassette.utils.aiosqlite_utils import CHECKPOINT_TRUNCATE_SQL, SQLITE_BUSY_TIMEOUT_MS
from hassette.utils.loop_guard import guard_not_in_event_loop

logger = logging.getLogger(__name__)

T = TypeVar("T")


class SyncCache:
    """Synchronous cache facade backed by stdlib ``sqlite3``.

    Assumes the ``cache_entries`` table already exists -- schema creation is
    ``AsyncCache.initialize()``'s responsibility, run once before this facade is handed out.
    It also relies on that check: ``_connect()`` applies ``WRITE_PRAGMAS`` (including the header-rewriting
    ``journal_mode``) with no check of its own, so it must only open a file ``initialize()`` already accepted.
    """

    def __init__(self, db_path: Path, default_ttl: int | None = None) -> None:
        self.db_path = db_path
        self.default_ttl = default_ttl

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, isolation_level=None, timeout=SQLITE_BUSY_TIMEOUT_MS / 1000)
        for pragma in WRITE_PRAGMAS:
            conn.execute(pragma)
        return conn

    # dup-ignore-start: @overloads and user-facing docstring must repeat on each cache class
    @overload
    def get(self, key: str, default: None = None) -> Any | None: ...
    @overload
    def get(self, key: str, default: T) -> T: ...
    def get(self, key: str, default: T | None = None) -> T | None:
        """Return the cached value for *key*, or *default* if missing or expired.

        A non-``None`` *default* types the result as the default's type. That type is
        the caller's assertion about what *key* holds: a stored value, including a
        stored ``None``, is returned as-is regardless of *default*.
        """
        # dup-ignore-end
        guard_not_in_event_loop("SyncCache.get")
        validate_key(key)
        conn = self._connect()
        try:
            cursor = conn.execute("SELECT value, expires_at FROM cache_entries WHERE key = ?", (key,))
            row = cursor.fetchone()
        finally:
            conn.close()

        if row is None:
            return default

        value_blob, expires_at = row
        if expires_at is not None and expires_at < time.time():
            self._delete_stale(key, value_blob, expires_at)
            return default

        result = deserialize(value_blob, key)
        if result is DESERIALIZE_FAILED:
            self._delete_stale(key, value_blob, expires_at)
            return default
        # deserialize() returns the unpickled value untyped (object) since the cache layer
        # never validates what callers stored -- trust the caller's T at this boundary.
        return cast("T", result)

    def set(self, key: str, value: object, ttl: int | None = None) -> None:
        """Serialize *value* and upsert it under *key* with a blocking SQLite write.

        ``ttl=None`` falls back to ``self.default_ttl``. ``ttl=0`` deletes any existing
        entry and does not store the new value.
        """
        guard_not_in_event_loop("SyncCache.set")
        validate_key(key)
        resolved_ttl = resolve_ttl(ttl, self.default_ttl)
        if resolved_ttl == 0:
            self.delete(key)
            return

        expires_at = time.time() + resolved_ttl if resolved_ttl is not None else None
        blob = serialize(value)
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO cache_entries (key, value, expires_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, expires_at = excluded.expires_at",
                (key, blob, expires_at),
            )
        finally:
            conn.close()

    def _delete_stale(self, key: str, value_blob: bytes, expires_at: float | None) -> None:
        """Delete a cache row only if it is still the exact row this reader observed.

        Prevents a concurrent writer's fresh value from being removed when this
        reader observes a stale or corrupt entry. Mirrors AsyncCache._delete_stale.
        """
        conn = self._connect()
        try:
            conn.execute(
                "DELETE FROM cache_entries WHERE key = ? AND value = ? AND expires_at IS ?",
                (key, value_blob, expires_at),
            )
        finally:
            conn.close()

    def delete(self, key: str) -> None:
        """Delete the row at *key*, if any, with a blocking SQLite write."""
        guard_not_in_event_loop("SyncCache.delete")
        validate_key(key)
        conn = self._connect()
        try:
            conn.execute("DELETE FROM cache_entries WHERE key = ?", (key,))
        finally:
            conn.close()

    def get_or_set(self, key: str, creator: Callable[[], T], ttl: int | None = None) -> T:
        """Return the cached value for *key*, calling *creator* and storing its result on miss."""
        cached = self.get(key, default=cast("T", MISSING))
        if cached is not MISSING:
            return cached
        value = creator()
        self.set(key, value, ttl=ttl)
        return value

    def clear(self) -> None:
        """Delete all entries, then ``VACUUM`` and truncate the WAL (best-effort) so the file shrinks."""
        guard_not_in_event_loop("SyncCache.clear")
        conn = self._connect()
        try:
            conn.execute("DELETE FROM cache_entries")
            conn.execute("VACUUM")  # autocommit connection, so not inside a transaction
            try:
                row = conn.execute(CHECKPOINT_TRUNCATE_SQL).fetchone()
            except sqlite3.Error:
                logger.exception("Cache clear: WAL checkpoint failed")
            else:
                log_checkpoint_outcome(row)
        finally:
            conn.close()

    def invalidate(self, *keys: str) -> None:
        """Delete every listed key in a single ``DELETE ... IN`` statement; no keys is a no-op."""
        guard_not_in_event_loop("SyncCache.invalidate")
        if not keys:
            return
        for key in keys:
            validate_key(key)
        conn = self._connect()
        try:
            placeholders = ",".join("?" for _ in keys)
            # placeholders is a fixed count of literal "?" characters, not user input -- not an injection vector.
            conn.execute(f"DELETE FROM cache_entries WHERE key IN ({placeholders})", keys)  # noqa: S608
        finally:
            conn.close()
