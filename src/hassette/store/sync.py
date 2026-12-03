"""Hand-written synchronous store facade using stdlib ``sqlite3``.

Not a ``Resource`` -- a plain object owned by :class:`~hassette.store.wrapper.AsyncStore`,
created during ``AsyncStore.initialize()``. Accessed via ``store.sync``.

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
from typing import Any, overload

from pydantic import JsonValue

from hassette.store._helpers import (
    MISSING,
    TABLE,
    WRITE_PRAGMAS,
    ScalarT,
    deserialize,
    log_checkpoint_outcome,
    resolve_ttl,
    serialize,
    validate_key,
)
from hassette.utils.aiosqlite_utils import CHECKPOINT_TRUNCATE_SQL, SQLITE_BUSY_TIMEOUT_MS
from hassette.utils.loop_guard import guard_not_in_event_loop

logger = logging.getLogger(__name__)


class SyncStore:
    """Synchronous store facade backed by stdlib ``sqlite3``.

    Assumes the ``store_entries`` table already exists -- schema creation is
    ``AsyncStore.initialize()``'s responsibility, run once before this facade is handed out.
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

    def _lookup(self, key: str) -> Any:
        """Return the decoded value at *key*, or ``MISSING`` when the row is absent or expired.

        An expired row is deleted before its bytes are decoded, so an expired undecodable row never raises.
        """
        validate_key(key)
        conn = self._connect()
        try:
            row = conn.execute(f"SELECT value, expires_at FROM {TABLE} WHERE key = ?", (key,)).fetchone()  # noqa: S608
        finally:
            conn.close()

        if row is None:
            return MISSING

        value_blob, expires_at = row
        if expires_at is not None and expires_at < time.time():
            self._delete_expired(key, value_blob, expires_at)
            return MISSING
        return deserialize(value_blob, key)

    def _delete_expired(self, key: str, value_blob: bytes, expires_at: float | None) -> None:
        """Delete an expired row only if it is still the exact row this reader observed.

        Prevents a concurrent writer's fresh value from being removed. Mirrors ``AsyncStore._delete_expired``.
        """
        conn = self._connect()
        try:
            conn.execute(
                f"DELETE FROM {TABLE} WHERE key = ? AND value = ? AND expires_at IS ?",  # noqa: S608
                (key, value_blob, expires_at),
            )
        finally:
            conn.close()

    def _write_value(self, key: str, value: object, ttl: int | None) -> bytes | None:
        """Serialize and upsert *value* under *key* and return its blob, or delete the row when the TTL resolves to 0.

        The TTL check comes first, so a ``ttl=0`` write deletes even when *value* can't be serialized.
        """
        resolved_ttl = resolve_ttl(ttl, self.default_ttl)
        if resolved_ttl == 0:
            self.delete(key)
            return None

        blob = serialize(value, key)

        expires_at = time.time() + resolved_ttl if resolved_ttl is not None else None
        conn = self._connect()
        try:
            conn.execute(
                f"INSERT INTO {TABLE} (key, value, expires_at) VALUES (?, ?, ?) "  # noqa: S608
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, expires_at = excluded.expires_at",
                (key, blob, expires_at),
            )
        finally:
            conn.close()
        return blob

    # dup-ignore-start: @overloads and user-facing docstring must repeat on each store class
    @overload
    def get(self, key: str) -> JsonValue: ...
    @overload
    def get(self, key: str, default: ScalarT) -> ScalarT: ...
    @overload
    def get(self, key: str, default: object) -> JsonValue: ...
    def get(self, key: str, default: object = None) -> Any:
        """Return the stored value for *key* as plain JSON data, or *default* if the row is missing or expired.

        The value comes back as JSON data (``dict``, ``list``, ``str``, ``int``, ``float``, ``bool`` or ``None``),
        whatever type was stored. Rebuild a model, dataclass, set, tuple, enum or datetime with
        ``Model.model_validate(value)`` or ``TypeAdapter(T).validate_python(value)``.

        A ``str``, ``int``, ``float`` or ``bool`` *default* types the result as the default's type; any other
        default types it as ``JsonValue``. A present row, including a stored ``None``, is returned as stored
        regardless of *default*.

        Raises:
            ValueError: The stored bytes aren't JSON (a corrupted or externally written row). The row is kept.
        """
        # dup-ignore-end
        guard_not_in_event_loop("SyncStore.get")
        value = self._lookup(key)
        return default if value is MISSING else value

    def set(self, key: str, value: object, ttl: int | None = None) -> None:
        """Store *value* under *key* as JSON, with a blocking SQLite write.

        Takes anything pydantic can serialize: JSON types, models, dataclasses, sets, tuples, enums and
        ``whenever`` datetimes, nested in any way. Reads return the JSON form (see ``get()``).

        ``ttl=None`` falls back to ``self.default_ttl``. ``ttl=0`` deletes any existing entry and does not store the
        new value.

        Raises:
            TypeError: Pydantic can't serialize *value*; the message names the key and the type.
        """
        guard_not_in_event_loop("SyncStore.set")
        validate_key(key)
        self._write_value(key, value, ttl)

    def delete(self, key: str) -> None:
        """Delete the row at *key*, if any, with a blocking SQLite write."""
        guard_not_in_event_loop("SyncStore.delete")
        validate_key(key)
        conn = self._connect()
        try:
            conn.execute(f"DELETE FROM {TABLE} WHERE key = ?", (key,))  # noqa: S608
        finally:
            conn.close()

    # dup-ignore-start: @overloads and user-facing docstring must repeat on each store class
    @overload
    def get_or_set(self, key: str, creator: Callable[[], ScalarT], ttl: int | None = None) -> ScalarT: ...
    @overload
    def get_or_set(self, key: str, creator: Callable[[], object], ttl: int | None = None) -> JsonValue: ...
    def get_or_set(self, key: str, creator: Callable[[], object], ttl: int | None = None) -> Any:
        """Return the stored value for *key*, calling *creator* and storing its result on a miss.

        A miss is a missing or expired row. On a miss the result is the JSON form of what *creator* returned,
        the same value every later ``get()`` returns. A stored ``None`` is a hit.

        Raises:
            ValueError: The stored bytes aren't JSON. *creator* is not called.
            TypeError: Pydantic can't serialize *creator*'s result.
        """
        # dup-ignore-end
        guard_not_in_event_loop("SyncStore.get_or_set")
        value = self._lookup(key)
        if value is not MISSING:
            return value
        created = creator()
        blob = self._write_value(key, created, ttl)
        if blob is None:  # ttl=0 deleted instead of storing; still return the JSON form
            blob = serialize(created, key)
        return deserialize(blob, key)

    def clear(self) -> None:
        """Delete all entries, then ``VACUUM`` and truncate the WAL (best-effort) so the file shrinks."""
        guard_not_in_event_loop("SyncStore.clear")
        conn = self._connect()
        try:
            conn.execute(f"DELETE FROM {TABLE}")  # noqa: S608
            conn.execute("VACUUM")  # autocommit connection, so not inside a transaction
            try:
                row = conn.execute(CHECKPOINT_TRUNCATE_SQL).fetchone()
            except sqlite3.Error:
                logger.exception("Store clear: WAL checkpoint failed")
            else:
                log_checkpoint_outcome(row)
        finally:
            conn.close()

    def invalidate(self, *keys: str) -> None:
        """Delete every listed key in a single ``DELETE ... IN`` statement; no keys is a no-op."""
        guard_not_in_event_loop("SyncStore.invalidate")
        if not keys:
            return
        for key in keys:
            validate_key(key)
        conn = self._connect()
        try:
            placeholders = ",".join("?" for _ in keys)
            # placeholders is a fixed count of literal "?" characters, not user input -- not an injection vector.
            conn.execute(f"DELETE FROM {TABLE} WHERE key IN ({placeholders})", keys)  # noqa: S608
        finally:
            conn.close()
