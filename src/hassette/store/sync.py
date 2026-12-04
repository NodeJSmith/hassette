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
    DefaultT,
    ScalarT,
    ValueT,
    decode,
    log_checkpoint_outcome,
    read_back_created,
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

    def _lookup(self, key: str, value_type: Any = MISSING) -> Any:
        """Return the value at *key* via :func:`decode` (as *value_type* unless ``MISSING``), or ``MISSING`` if absent.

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
        return decode(value_blob, key, value_type)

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

    def _upsert(self, key: str, blob: bytes, resolved_ttl: int | None) -> None:
        """Insert or replace the row at *key* with already-serialized *blob*, expiring after *resolved_ttl* seconds.

        Callers resolve the TTL first and delete instead of calling this when it resolves to 0.
        """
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

    # dup-ignore-start: @overloads and user-facing docstring must repeat on each store class
    @overload
    def get(self, key: str, *, type: type[ValueT]) -> ValueT | None: ...
    @overload
    def get(self, key: str, default: DefaultT, *, type: type[ValueT]) -> ValueT | DefaultT: ...
    # The `Any` fallback must follow the `type[ValueT]` overloads, or it would capture class and alias reads.
    @overload
    def get(self, key: str, default: object = ..., *, type: Any) -> Any: ...
    @overload
    def get(self, key: str) -> JsonValue: ...
    @overload
    def get(self, key: str, default: ScalarT) -> ScalarT: ...
    @overload
    def get(self, key: str, default: object) -> JsonValue: ...
    def get(self, key: str, default: object = None, *, type: Any = MISSING) -> Any:
        """Return the stored value for *key*, or *default* if the row is missing or expired.

        With ``type=``, a present row is validated into that type and comes back as it: a model, dataclass, set,
        tuple, enum or ``whenever`` datetime, nested in any way (``type=set[Person]``). A class or generic alias
        types the result as ``type`` (or ``type | None``, or ``type | <default's type>``). Any other form pydantic
        validates (``Instant | None``, ``Literal[...]``, ``Annotated[...]``) is accepted and types the result as
        ``Any``, so annotate the variable. ``type=None`` is a typed read too: it validates the row as ``None``.

        Without ``type=``, the value comes back as JSON data (``dict``, ``list``, ``str``, ``int``, ``float``,
        ``bool`` or ``None``), whatever type was stored. A ``str``, ``int``, ``float`` or ``bool`` *default* types
        the result as the default's type; any other default types it as ``JsonValue``.

        *default* applies only to a missing or expired row, and is returned as-is, never validated. A present row is
        never replaced by *default*: a stored ``None`` comes back as ``None`` untyped, and with a ``type=`` that
        doesn't admit ``None`` it raises like any row that doesn't fit (read optional values with
        ``type=X | None``).

        Raises:
            ValueError: The stored bytes aren't JSON (a corrupted or externally written row). With ``type=``, also
                a row that doesn't fit ``type``, as pydantic's ``ValidationError`` (a ``ValueError``) with a note
                naming the key. The row is kept either way.
        """
        # dup-ignore-end
        guard_not_in_event_loop("SyncStore.get")
        value = self._lookup(key, type)
        return default if value is MISSING else value

    def set(self, key: str, value: object, ttl: int | None = None) -> None:
        """Store *value* under *key* as JSON, with a blocking SQLite write.

        Takes anything pydantic can serialize: JSON types, models, dataclasses, sets, tuples, enums and
        ``whenever`` datetimes, nested in any way. ``get(key, type=...)`` reads it back as that type; an untyped
        ``get()`` returns the JSON form.

        ``ttl=None`` falls back to ``self.default_ttl``. ``ttl=0`` deletes any existing entry and does not store the
        new value.

        Raises:
            TypeError: Pydantic can't serialize *value*; the message names the key and the type.
        """
        guard_not_in_event_loop("SyncStore.set")
        validate_key(key)
        resolved_ttl = resolve_ttl(ttl, self.default_ttl)
        if resolved_ttl == 0:
            self.delete(key)
            return
        self._upsert(key, serialize(value, key), resolved_ttl)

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
    def get_or_set(
        self, key: str, creator: Callable[[], ValueT], ttl: int | None = None, *, type: type[ValueT]
    ) -> ValueT: ...
    @overload
    def get_or_set(self, key: str, creator: Callable[[], object], ttl: int | None = None, *, type: Any) -> Any: ...
    @overload
    def get_or_set(self, key: str, creator: Callable[[], ScalarT], ttl: int | None = None) -> ScalarT: ...
    @overload
    def get_or_set(self, key: str, creator: Callable[[], object], ttl: int | None = None) -> JsonValue: ...
    def get_or_set(
        self,
        key: str,
        creator: Callable[[], object],
        ttl: int | None = None,
        *,
        type: Any = MISSING,
    ) -> Any:
        """Return the stored value for *key*, computing and storing it via *creator* on a miss.

        A miss is a missing or expired row. On a miss the result is what *creator* returned, read back the way
        every later ``get()`` with the same ``type=`` reads it: validated into ``type``, or its JSON form without
        one. A stored ``None`` is a hit. ``type=`` accepts the same forms as ``get()``; with a class or generic
        alias, *creator* must return that type.

        With ``type=``, *creator*'s result is validated before it is written. A result that doesn't fit raises and
        nothing is stored, so the key stays a miss and a fixed *creator* succeeds on the next call. A present row
        that doesn't fit (for example, one written before the app's model changed) raises without calling
        *creator*; to rebuild it, catch ``pydantic.ValidationError``, ``delete()`` the key and call again.

        Raises:
            ValueError: The stored bytes aren't JSON, or (with ``type=``) the row or *creator*'s result doesn't fit
                ``type``, as pydantic's ``ValidationError`` with a note naming the key. On a hit *creator* is not
                called; a result that doesn't fit is not stored.
            TypeError: Pydantic can't serialize *creator*'s result.
        """
        # dup-ignore-end
        guard_not_in_event_loop("SyncStore.get_or_set")
        value = self._lookup(key, type)
        if value is not MISSING:
            return value
        created = creator()
        resolved_ttl = resolve_ttl(ttl, self.default_ttl)
        if resolved_ttl == 0:  # deletes instead of storing (even if validation then fails), still returns the result
            self.delete(key)
            result, _ = read_back_created(created, key, type)
            return result
        result, blob = read_back_created(created, key, type)  # validates before anything is written
        self._upsert(key, blob, resolved_ttl)
        return result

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
