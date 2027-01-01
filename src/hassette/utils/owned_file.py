"""Opening the single-file SQLite stores Hassette owns: check read-only first, then open for writing, or refuse.

``hassette-state.db`` and ``hassette-auth.db`` share this flow. An owned file is never deleted, moved or recreated. One
that is corrupt or newer than the code is refused as a whole, and left exactly as it was.
"""

import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import aiosqlite

from hassette.exceptions.storage import StoreKind, StoreRefusedError
from hassette.utils.aiosqlite_utils import (
    SQLITE_BUSY_TIMEOUT_MS,
    SQLITE_BUSY_TIMEOUT_SECONDS,
    check_file,
    connect_daemon,
    execute_pragma_waiting,
    is_corruption,
    read_only_uri,
    stop_connection_sync,
)

OWNED_FILE_PRAGMAS = (
    "PRAGMA journal_mode = WAL",
    f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}",
    "PRAGMA synchronous = FULL",
)
"""The writable connection's pragmas, in order. Not the app store's ``WRITE_PRAGMAS``, which sets ``NORMAL``.

``FULL`` fsyncs the WAL on every commit, so a committed value survives a power cut. An entity value is committed before
it is published to Home Assistant (spec 157 D10), and under ``NORMAL`` a power cut could roll back a switch value Home
Assistant has already shown, or bring back a revoked token. ``journal_mode`` rewrites the file header, so these run only
after the open check.
"""


@dataclass(frozen=True, slots=True)
class OwnedFileFormat:
    """What one kind of owned file holds, as ``open_owned_file()`` needs to know it."""

    store: StoreKind
    """How a refusal of this file names its store."""

    table: str
    """The table whose first row the open check reads."""

    supported_version: int
    """The ``PRAGMA user_version`` this code writes and the highest it reads; a file stamped higher is refused.

    Bump it only when older code would misread or lose data in the new format.
    """

    schema: tuple[str, ...]
    """``CREATE ... IF NOT EXISTS`` statements, run on every open."""


async def open_owned_file[T](
    path: Path, file_format: OwnedFileFormat, read: Callable[[aiosqlite.Connection], Awaitable[T]], empty: T
) -> tuple[aiosqlite.Connection, T]:
    """Check the file and read it read-only, then open the writable connection and set the file up.

    The check and the read run on their own read-only connection, closed before the writable one opens, so a refused
    file and its ``-wal`` are left exactly as they were (SQLite may add a ``-shm``, its rebuildable WAL index). A
    writable connection would change it even without a write: SQLite checkpoints a WAL file's pending frames into the
    main file when the last writable connection closes.

    Args:
        path: The file. A missing one is created, in a folder that exists.
        file_format: What the file holds.
        read: Reads what the store loads at open. Not called for a missing file, or one without the format's table.
        empty: What to return in place of ``read``'s result when it wasn't called.

    Returns:
        The writable connection, in autocommit mode, and what ``read`` returned.

    Raises:
        StoreRefusedError: The file is newer than this code, or SQLite reports it as damaged (chained from its error).
        sqlite3.Error, OSError: Any other failure, such as permissions, I/O or a full disk.
    """
    try:
        # read_only_uri() raises rather than creating a missing file, so one deleted after this check fails the open
        # instead of loading as empty; Hassette never deletes it.
        loaded = await read_checked(path, file_format, read, empty) if path.exists() else empty  # noqa: ASYNC240 - one stat
        return await open_writable(path, file_format), loaded
    except sqlite3.Error as exc:
        if is_corruption(exc):
            raise StoreRefusedError(path, "corrupt", store=file_format.store) from exc
        raise


async def read_checked[T](
    path: Path, file_format: OwnedFileFormat, read: Callable[[aiosqlite.Connection], Awaitable[T]], empty: T
) -> T:
    """Check the existing file and run ``read``, on a read-only connection closed before returning."""
    conn = await connect_daemon(
        read_only_uri(path), uri=True, isolation_level=None, timeout=SQLITE_BUSY_TIMEOUT_SECONDS
    )
    try:
        has_table = await check_file(
            conn,
            path,
            table=file_format.table,
            supported_version=file_format.supported_version,
            store=file_format.store,
        )
        return await read(conn) if has_table else empty
    finally:
        await conn.close()


async def open_writable(path: Path, file_format: OwnedFileFormat) -> aiosqlite.Connection:
    """Open the writable connection, and set the file's pragmas, schema and version."""
    conn = await connect_daemon(path, isolation_level=None, timeout=SQLITE_BUSY_TIMEOUT_SECONDS)
    try:
        for pragma in OWNED_FILE_PRAGMAS:
            await execute_pragma_waiting(conn, pragma)
        for statement in file_format.schema:
            await conn.execute(statement)
        await conn.execute(f"PRAGMA user_version = {file_format.supported_version}")
    except BaseException:
        stop_connection_sync(conn)
        raise
    return conn
