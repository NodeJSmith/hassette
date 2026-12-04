"""Async store backed by ``aiosqlite``, using a read/write connection pair in WAL mode."""

import contextlib
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, overload

import aiosqlite
from pydantic import JsonValue

from hassette.exceptions import StoreRefusedError
from hassette.store._helpers import (
    MISSING,
    SCHEMA_DDL,
    SUPPORTED_SCHEMA_VERSION,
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
from hassette.store.sync import SyncStore
from hassette.utils.aiosqlite_utils import (
    CHECKPOINT_TRUNCATE_SQL,
    SQLITE_BUSY_TIMEOUT_MS,
    check_file,
    close_connection_pair,
    connect_daemon,
    execute_pragma_waiting,
    is_corruption,
    stop_connection_sync,
    table_exists,
)

logger = logging.getLogger(__name__)


NOT_INITIALIZED_MSG = "AsyncStore is not initialized -- call initialize() first"


class AsyncStore:
    """A durable key-value store in one SQLite file, with values stored as JSON.

    A plain class (not a ``Resource``) -- ``App`` creates one as ``self.store`` and manages its lifecycle
    explicitly via ``initialize()``/``close()``. It also works on its own, outside an app::

        store = AsyncStore(tmp_path / "store.db")
        await store.initialize()
        await store.set("count", 3)
        await store.close()

    Uses two ``aiosqlite`` connections (a read/write pair) in WAL mode, matching the pattern in
    ``database_service.py``.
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
        self._sync: SyncStore | None = None

    @property
    def sync(self) -> SyncStore:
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
        ``user_version``, then a one-row read of ``store_entries`` when the table exists. A file newer than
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
            created = await self._setup()
        except Exception as exc:
            with contextlib.suppress(Exception):
                await self._close_connections()
            if isinstance(exc, sqlite3.Error) and is_corruption(exc):
                raise StoreRefusedError(self.db_path, "corrupt") from exc
            raise
        except BaseException:
            # Cancellation mid-setup must still close the write connection, or it keeps holding the write lock.
            with contextlib.suppress(Exception):
                await self._close_connections()
            raise

        self._sync = SyncStore(self.db_path, self.default_ttl)

        if created:
            logger.info("Created empty store at %s", self.db_path)

    async def _setup(self) -> bool:
        """Run ``initialize()``'s steps: open the write connection, check the file, configure it, open the reader.

        A file without the store table gets the table and the ``SUPPORTED_SCHEMA_VERSION`` stamp in one transaction,
        so every store this code creates records the JSON value format, even when an earlier open failed after
        SQLite created the file. Instances that share a ``store_key`` can open a new file at the same moment, so the
        table is checked again under the write lock and only the instance that runs the DDL reports creating it.

        Returns:
            Whether this open created the store. ``False`` when another instance created it first.
        """
        self._write = await connect_daemon(self.db_path, isolation_level=None, timeout=SQLITE_BUSY_TIMEOUT_MS / 1000)
        self._write.row_factory = aiosqlite.Row
        has_table = await self._check_file()
        for pragma in WRITE_PRAGMAS:
            await execute_pragma_waiting(self._write, pragma)
        created = False
        if not has_table:
            # has_table came from a read without the write lock, so another instance sharing this store_key may
            # have created the table since. Checking again under the lock makes the check and the DDL one step.
            await self._write.execute("BEGIN IMMEDIATE")
            created = not await table_exists(self._write, TABLE)
            if created:
                for statement in SCHEMA_DDL:
                    await self._write.execute(statement)
                await self._write.execute(f"PRAGMA user_version = {SUPPORTED_SCHEMA_VERSION}")
            await self._write.execute("COMMIT")

        self._read = await connect_daemon(self.db_path, isolation_level=None, timeout=SQLITE_BUSY_TIMEOUT_MS / 1000)
        self._read.row_factory = aiosqlite.Row
        await self._read.execute("PRAGMA query_only = ON")
        await self._read.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
        return created

    async def _check_file(self) -> bool:
        """Run the owned stores' open-time check (:func:`~hassette.utils.aiosqlite_utils.check_file`) on this file.

        Returns:
            Whether the store table exists.

        Raises:
            StoreRefusedError: The file's ``user_version`` is above ``SUPPORTED_SCHEMA_VERSION`` (``"too_new"``).
            sqlite3.Error: A read failed; ``initialize()`` classifies it.
        """
        return await check_file(
            self._write_conn,
            self.db_path,
            table=TABLE,
            supported_version=SUPPORTED_SCHEMA_VERSION,
            store="store",
        )

    async def _close_connections(self) -> None:
        """Close both connections, attempting each even if the other fails.

        Propagates the first close failure rather than swallowing it: ``App.cleanup()`` relies on
        that to distinguish a clean close from one that left a connection or background thread in
        an unknown state, so ``_run_post_hook_shutdown_stage()`` records a ``FAILED`` shutdown
        outcome instead of ``DONE`` for a store that never confirmed it closed. See
        ``close_connection_pair()`` for the close and cancellation mechanics.
        """
        await close_connection_pair(self, self.CONN_ATTRS, logger)

    async def _delete_expired(self, key: str, value_blob: bytes, expires_at: float | None) -> None:
        """Delete an expired row only if it is still the exact row this reader observed.

        Prevents a concurrent writer's fresh value from being removed. Matching on ``expires_at`` as well as the
        bytes matters because rewriting the same value encodes to identical bytes; every ``set()`` writes a new
        ``expires_at``, so the pair identifies the row.
        """
        await self._write_conn.execute(
            f"DELETE FROM {TABLE} WHERE key = ? AND value = ? AND expires_at IS ?",  # noqa: S608
            (key, value_blob, expires_at),
        )

    async def _lookup(self, key: str, value_type: Any = MISSING) -> Any:
        """Return the value at *key* via :func:`decode` (as *value_type* unless ``MISSING``), or ``MISSING`` if absent.

        An expired row is deleted before its bytes are decoded, so an expired undecodable row never raises.
        """
        validate_key(key)
        async with self._read_conn.execute(f"SELECT value, expires_at FROM {TABLE} WHERE key = ?", (key,)) as cursor:  # noqa: S608
            row = await cursor.fetchone()

        if row is None:
            return MISSING

        value_blob, expires_at = row
        if expires_at is not None and expires_at < time.time():
            await self._delete_expired(key, value_blob, expires_at)
            return MISSING
        return decode(value_blob, key, value_type)

    async def _upsert(self, key: str, blob: bytes, resolved_ttl: int | None) -> None:
        """Insert or replace the row at *key* with already-serialized *blob*, expiring after *resolved_ttl* seconds.

        Callers resolve the TTL first and delete instead of calling this when it resolves to 0.
        """
        expires_at = time.time() + resolved_ttl if resolved_ttl is not None else None
        await self._write_conn.execute(
            f"INSERT INTO {TABLE} (key, value, expires_at) VALUES (?, ?, ?) "  # noqa: S608
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, expires_at = excluded.expires_at",
            (key, blob, expires_at),
        )

    # dup-ignore-start: @overloads and user-facing docstring must repeat on each store class
    @overload
    async def get(self, key: str, *, type: type[ValueT]) -> ValueT | None: ...
    @overload
    async def get(self, key: str, default: DefaultT, *, type: type[ValueT]) -> ValueT | DefaultT: ...
    # The `Any` fallback must follow the `type[ValueT]` overloads, or it would capture class and alias reads.
    @overload
    async def get(self, key: str, default: object = ..., *, type: Any) -> Any: ...
    @overload
    async def get(self, key: str) -> JsonValue: ...
    @overload
    async def get(self, key: str, default: ScalarT) -> ScalarT: ...
    @overload
    async def get(self, key: str, default: object) -> JsonValue: ...
    async def get(self, key: str, default: object = None, *, type: Any = MISSING) -> Any:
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
        value = await self._lookup(key, type)
        return default if value is MISSING else value

    async def set(self, key: str, value: object, ttl: int | None = None) -> None:
        """Store *value* under *key* as JSON.

        Takes anything pydantic can serialize: JSON types, models, dataclasses, sets, tuples, enums and
        ``whenever`` datetimes, nested in any way. ``get(key, type=...)`` reads it back as that type; an untyped
        ``get()`` returns the JSON form.

        ``ttl=None`` falls back to ``self.default_ttl``. ``ttl=0`` deletes any existing entry and does not store the
        new value.

        Raises:
            TypeError: Pydantic can't serialize *value*; the message names the key and the type.
        """
        validate_key(key)
        resolved_ttl = resolve_ttl(ttl, self.default_ttl)
        if resolved_ttl == 0:
            await self.delete(key)
            return
        await self._upsert(key, serialize(value, key), resolved_ttl)

    async def delete(self, key: str) -> None:
        """Delete the entry at *key*, if any."""
        validate_key(key)
        await self._write_conn.execute(f"DELETE FROM {TABLE} WHERE key = ?", (key,))  # noqa: S608

    # dup-ignore-start: @overloads and user-facing docstring must repeat on each store class
    @overload
    async def get_or_set(
        self, key: str, creator: Callable[[], Awaitable[ValueT]], ttl: int | None = None, *, type: type[ValueT]
    ) -> ValueT: ...
    @overload
    async def get_or_set(
        self, key: str, creator: Callable[[], Awaitable[object]], ttl: int | None = None, *, type: Any
    ) -> Any: ...
    @overload
    async def get_or_set(
        self, key: str, creator: Callable[[], Awaitable[ScalarT]], ttl: int | None = None
    ) -> ScalarT: ...
    @overload
    async def get_or_set(
        self, key: str, creator: Callable[[], Awaitable[object]], ttl: int | None = None
    ) -> JsonValue: ...
    async def get_or_set(
        self,
        key: str,
        creator: Callable[[], Awaitable[object]],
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
        value = await self._lookup(key, type)
        if value is not MISSING:
            return value
        created = await creator()
        resolved_ttl = resolve_ttl(ttl, self.default_ttl)
        if resolved_ttl == 0:  # deletes instead of storing (even if validation then fails), still returns the result
            await self.delete(key)
            result, _ = read_back_created(created, key, type)
            return result
        result, blob = read_back_created(created, key, type)  # validates before anything is written
        await self._upsert(key, blob, resolved_ttl)
        return result

    async def clear(self) -> None:
        """Delete all entries, then ``VACUUM`` and truncate the WAL so the file shrinks.

        The vacuum works whatever the file's ``auto_vacuum`` mode. The WAL truncation is best-effort:
        a blocked or failed checkpoint is logged, not raised, since the entries are already gone.
        """
        await self._write_conn.execute(f"DELETE FROM {TABLE}")  # noqa: S608
        await self._write_conn.execute("VACUUM")  # needs autocommit: cannot run inside a transaction
        try:
            async with self._write_conn.execute(CHECKPOINT_TRUNCATE_SQL) as cursor:
                row = await cursor.fetchone()
        except sqlite3.Error:
            logger.exception("Store clear: WAL checkpoint failed")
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
        await self._write_conn.execute(f"DELETE FROM {TABLE} WHERE key IN ({placeholders})", keys)  # noqa: S608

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
