"""aiosqlite helpers: opening, busy-pragma waits, the owned stores' open-time check, teardown, and file moves."""

import asyncio
import logging
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import aiosqlite

from hassette.exceptions.storage import StoreKind, StoreRefusedError

LOGGER = logging.getLogger(__name__)

SQLITE_BUSY_TIMEOUT_MS = 5000
"""SQLite busy_timeout (ms) for every hassette connection: the telemetry database, the app stores, and
database snapshots."""

SQLITE_BUSY_TIMEOUT_SECONDS = SQLITE_BUSY_TIMEOUT_MS / 1000
"""``SQLITE_BUSY_TIMEOUT_MS`` in seconds, the unit ``sqlite3.connect()``'s ``timeout`` takes."""

STOP_JOIN_TIMEOUT_SECONDS = 0.1
"""Bound on ``Thread.join()`` while stopping a connection synchronously.

Closing a local sqlite handle is normally sub-millisecond; this timeout exists only to avoid the
cross-thread ``RuntimeError`` race described in ``stop_connection_sync()``'s docstring, not to
tolerate a slow close. Kept short because the caller blocks the event loop thread for the
duration.
"""

CONNECTION_CLOSE_JOIN_TIMEOUT_SECONDS = 5.0
"""Bound on awaiting a closed aiosqlite connection's background thread via ``asyncio.to_thread()``.

Unlike ``STOP_JOIN_TIMEOUT_SECONDS``, this join runs off the event loop thread, so it can afford to
wait longer for a clean exit before giving up and just logging a warning.
"""

PRIMARY_CODE_MASK = 0xFF
"""SQLite extended result codes carry the primary code in their low 8 bits."""

CORRUPTION_CODES = frozenset({sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})
"""Primary SQLite result codes that mean the file itself is damaged or not a database.

Every other code (BUSY, LOCKED, FULL, IOERR, CANTOPEN, READONLY, PERM) means a healthy file couldn't be used right
now, so it propagates as an ordinary error rather than a refusal that calls the file corrupt.
"""

BUSY_RETRY_INTERVAL_SECONDS = 0.01
"""Pause between attempts in :func:`execute_pragma_waiting`."""

CHECKPOINT_TRUNCATE_SQL = "PRAGMA wal_checkpoint(TRUNCATE)"
"""Checkpoints the WAL into the main file and truncates it to zero bytes."""


def checkpoint_blocked(row: Sequence[Any] | None) -> bool:
    """Return True if a ``CHECKPOINT_TRUNCATE_SQL`` result row says the checkpoint didn't complete.

    SQLite doesn't raise when a checkpoint is blocked (SQLITE_BUSY): the pragma returns a row whose
    first column is nonzero instead. A missing row counts as blocked.
    """
    return row is None or row[0] != 0


def is_corruption(exc: sqlite3.Error) -> bool:
    """Return True if SQLite reported *exc* with a corruption result code.

    The one classifier for every database Hassette opens, so they agree on what "corrupt" means. Masks the extended
    code down to its primary code, so ``SQLITE_CORRUPT_INDEX`` and its siblings count too. An error SQLite didn't
    raise has no ``sqlite_errorcode`` and never counts.
    """
    return primary_code(exc) in CORRUPTION_CODES


def is_busy(exc: sqlite3.Error) -> bool:
    """Return True if SQLite reported *exc* with a BUSY result code (``database is locked``)."""
    return primary_code(exc) == sqlite3.SQLITE_BUSY


def primary_code(exc: sqlite3.Error) -> int | None:
    """Return the primary result code SQLite reported *exc* with, or None for an error SQLite didn't raise."""
    code = getattr(exc, "sqlite_errorcode", None)
    return None if code is None else code & PRIMARY_CODE_MASK


async def execute_pragma_waiting(conn: aiosqlite.Connection, pragma: str) -> None:
    """Run *pragma* on *conn*, retrying while SQLite reports it busy until ``SQLITE_BUSY_TIMEOUT_SECONDS`` has passed.

    The connection's busy timeout doesn't cover every statement: switching ``journal_mode`` to WAL needs a lock on
    the whole file, and SQLite fails it at once with SQLITE_BUSY when another connection is opening the same new
    file. Waiting it out here gives that switch the same budget every other statement already has. The last busy
    error is raised once the budget has passed; any other error is raised at once. An attempt started just before the
    deadline can still wait out the connection's own busy timeout, so the worst case is about twice the budget.
    """
    deadline = asyncio.get_running_loop().time() + SQLITE_BUSY_TIMEOUT_SECONDS
    while True:
        try:
            await conn.execute(pragma)
        except sqlite3.OperationalError as exc:
            if not is_busy(exc) or asyncio.get_running_loop().time() >= deadline:
                raise
            LOGGER.debug("%s hit a busy database, retrying", pragma)
            await asyncio.sleep(BUSY_RETRY_INTERVAL_SECONDS)
        else:
            return


async def table_exists(conn: aiosqlite.Connection, table: str) -> bool:
    """Whether ``table`` exists in the database ``conn`` is open on."""
    async with conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)) as cursor:
        return await cursor.fetchone() is not None


async def check_file(
    conn: aiosqlite.Connection, path: Path, *, table: str, supported_version: int, store: StoreKind
) -> bool:
    """Refuse a file newer than the code, and read enough of it that a damaged header or schema raises now.

    Reads only. Pass a read-only connection (:func:`read_only_uri`) so a refused file is left as it was: closing a
    writable connection checkpoints a pending WAL into the file. ``AsyncStore`` still checks on its writable
    connection until #3285 moves it onto the same flow. A garbage file fails the first read with
    ``SQLITE_NOTADB`` and a damaged schema page fails the ``sqlite_master`` lookup with ``SQLITE_CORRUPT``. Damage
    deeper in ``table`` isn't caught here: it surfaces on the read or write that reaches it.

    A read that fails propagates as the raw ``sqlite3.Error``; the caller turns a corruption code (see
    :func:`is_corruption`) into the ``"corrupt"`` refusal.

    Args:
        conn: An open connection to the file.
        path: The file, for the refusal.
        table: The store's table; when it exists, one row of it is read.
        supported_version: The highest ``PRAGMA user_version`` the code reads.
        store: Which store the file is, for the refusal.

    Returns:
        Whether ``table`` exists.

    Raises:
        StoreRefusedError: The file's ``user_version`` is above ``supported_version`` (``"too_new"``).
        sqlite3.Error: A read failed.
    """
    async with conn.execute("PRAGMA user_version") as cursor:
        row = await cursor.fetchone()
    found = row[0] if row is not None else 0
    if found > supported_version:
        raise StoreRefusedError(path, "too_new", store=store, found=found, supported=supported_version)

    has_table = await table_exists(conn, table)
    if has_table:
        # table is a constant the calling store owns, never user input.
        async with conn.execute(f"SELECT 1 FROM {table} LIMIT 1") as cursor:  # noqa: S608
            await cursor.fetchone()
    return has_table


def read_only_uri(path: Path) -> str:
    """The ``mode=ro`` URI for ``path``; connect with ``uri=True``.

    A read-only connection never checkpoints a WAL into the file when it closes, and opening a missing file raises
    instead of creating it empty.
    """
    return f"{path.resolve().as_uri()}?mode=ro"


async def connect_daemon(database: str | Path, **kwargs: Any) -> aiosqlite.Connection:
    """Open an aiosqlite connection whose worker thread is a daemon.

    aiosqlite creates a non-daemon background thread per connection. If the connection
    is not closed cleanly (e.g. CancelledError during shutdown), the thread blocks
    interpreter exit indefinitely. Setting daemon=True before start() lets the interpreter
    exit even if the thread is still alive.

    No public API exists for this — see aiosqlite#299.

    Replaces ``await conn`` with its own version of aiosqlite's private ``Connection._connect()``. When that await is
    cancelled, aiosqlite drops the ``sqlite3`` connection its thread is opening without closing it. Here the worker
    thread assigns ``conn._connection`` as part of the open, so the close that ``stop()`` queues behind it finds it.
    If the event loop closes before the open finishes, the worker dies before reaching that close.
    """
    conn = aiosqlite.connect(database, **kwargs)
    conn._thread.daemon = True

    # The worker holds the last callable it ran until the next one arrives. If that callable referenced conn, a
    # connection dropped unclosed would never be collected and aiosqlite's __del__ cleanup would never run. So
    # open_on_worker pops conn out of a list, leaving no reference to it once the open is done.
    handoff = [conn]

    def open_on_worker() -> None:
        opening = handoff.pop()
        opening._connection = opening._connector()

    opened = asyncio.get_running_loop().create_future()
    conn._thread.start()
    conn._tx.put_nowait((opened, open_on_worker))
    try:
        await opened
    except BaseException:
        conn.stop()
        raise
    return conn


def stop_connection_sync(conn: aiosqlite.Connection | None) -> None:
    """Synchronously stop an aiosqlite connection's background thread, bypassing the async close protocol.

    ``Connection.stop()`` (unlike ``close()``) is synchronous -- it queues a close on the
    connection's own background thread and returns immediately. Used on force-terminal paths that
    cannot ``await`` anything (``App._force_terminal()``, ``DatabaseService._force_terminal()``).

    Joins the thread (bounded, brief) after calling ``stop()``. ``stop()`` hands the actual close
    off to the connection's background thread, which reports back to the *current* event loop via
    ``call_soon_threadsafe()`` once done. If that loop closes before the thread gets scheduled, the
    callback raises ``RuntimeError: Event loop is closed`` on the background thread -- unrelated to
    whether the underlying sqlite3 connection actually closed (it did; the close runs before the
    callback). Joining here keeps this call blocking only until the thread finishes, which happens
    on the *current* loop's own thread and therefore guarantees the loop cannot close out from
    under it in the interim.

    No-op when ``conn`` is ``None``.
    """
    if conn is None:
        return
    conn.stop()
    thread = getattr(conn, "_thread", None)
    if thread is not None and thread.is_alive():
        thread.join(timeout=STOP_JOIN_TIMEOUT_SECONDS)


async def close_connection_pair(
    owner: object,
    attrs: tuple[str, ...],
    logger: logging.Logger,
) -> None:
    """Close a read/write aiosqlite connection pair (or a lone connection), tolerating ``CancelledError``.

    Every connection is always attempted, always joined, and always cleared, whatever the one
    before it did. Each is then handled one of three ways:

    - **Clean close:** join the background thread, bounded by
      ``CONNECTION_CLOSE_JOIN_TIMEOUT_SECONDS`` and run off the event loop via
      ``asyncio.to_thread()``. ``close()`` returning does not mean the thread has exited.
    - **Close raised:** log it, ``stop()`` the connection, then join as above. There is still a
      time budget, so it is worth waiting for the worker to wind down.
    - **Cancelled** (during either the close or that join): ``stop_connection_sync()``'s short
      blocking join instead of the long one. Any connection after it gets the same: the one cancellation
      has been delivered, so nothing would interrupt another await.

    Re-raises the first failure once both connections are handled, a ``CancelledError`` taking
    precedence over a non-cancel error regardless of which connection raised first. Nothing is
    swallowed: both callers feed teardown accounting that has to tell a clean close from one that
    left a connection in an unknown state, and a close that never confirmed must not be recorded as
    a restart-safe teardown.

    Args:
        owner: The object holding the connection attributes (e.g. an ``AsyncStore`` or
            ``DatabaseService`` instance).
        attrs: The attribute names on *owner* holding ``aiosqlite.Connection | None``, closed
            in the order given. Order is load-bearing: the connection closed last is the one that
            performs the WAL checkpoint, and an earlier connection's failure is the one re-raised.
        logger: Logger to report non-cancel close failures and slow thread exits to.

    Raises:
        BaseException: The first ``CancelledError`` if either connection's close or join was
            cancelled, otherwise the first non-cancel close exception, if any.
    """
    first_error: Exception | None = None
    first_cancel: BaseException | None = None
    for attr in attrs:
        conn: aiosqlite.Connection | None = getattr(owner, attr)
        if conn is None:
            continue

        if first_cancel is not None:
            stop_connection_sync(conn)
            setattr(owner, attr, None)
            continue

        cancelled: BaseException | None = None
        try:
            await _close_interruptibly(conn)
        except asyncio.CancelledError as exc:  # noqa: ASYNC103 — re-raised after both connections are handled
            cancelled = exc
        except Exception as exc:
            logger.exception("Failed to close %s — falling back to sync stop()", attr)
            conn.stop()
            if first_error is None:
                first_error = exc

        if cancelled is None:
            cancelled = await _join_worker_thread_or_cancellation(conn, attr, logger)

        if cancelled is not None:
            # Cancellation means the caller's shutdown deadline has already expired, and asyncio
            # cancellation is edge-triggered -- an expired asyncio.timeout() will not interrupt any
            # further await here. Force the worker down with the short blocking join rather than
            # silently overrunning the caller's hook/cleanup budget by seconds per connection.
            stop_connection_sync(conn)
            first_cancel = cancelled

        setattr(owner, attr, None)
    if first_cancel is not None:
        raise first_cancel
    if first_error is not None:
        raise first_error


async def _close_interruptibly(conn: aiosqlite.Connection) -> None:
    """Await ``conn.close()``, ending at once if the caller is cancelled while the worker thread is stuck.

    aiosqlite's ``close()`` awaits the worker again while it handles a cancellation. A task is cancelled only
    once by an expired ``asyncio.timeout()``, so awaiting ``close()`` directly would wait for the stuck close
    to finish however short the timeout was. Running it as its own task lets this cancel it at every await.
    """
    # The constructor, not create_task(): the loop's task factory assigns new tasks to a TaskBucket, and a
    # bucket that is shutting down cancels them before they run.
    closing = asyncio.Task(conn.close(), name="aiosqlite:close")
    try:
        await asyncio.shield(closing)
    except asyncio.CancelledError:
        while not closing.done():
            closing.cancel()
            await asyncio.sleep(0)
        raise


async def _join_worker_thread_or_cancellation(
    conn: aiosqlite.Connection,
    attr: str,
    logger: logging.Logger,
) -> asyncio.CancelledError | None:
    """Wait off the event loop for *conn*'s background thread to exit, bounded and non-fatal.

    **Returns** a ``CancelledError`` rather than raising it, so the caller can finish handling this
    connection and move on to the next instead of unwinding mid-teardown. Turning that return into
    a ``raise`` -- the otherwise idiomatic thing to do -- silently breaks
    ``close_connection_pair()``'s guarantee that both connections are always closed and cleared.

    A thread still alive at the timeout is logged and left alone: ``connect_daemon()`` makes these
    threads daemons precisely so a wedged one cannot block interpreter exit.
    """
    thread = getattr(conn, "_thread", None)
    if thread is None or not thread.is_alive():
        return None
    try:
        await asyncio.to_thread(thread.join, CONNECTION_CLOSE_JOIN_TIMEOUT_SECONDS)
    except asyncio.CancelledError as exc:  # noqa: ASYNC103 — returned to the caller, which re-raises it
        return exc  # noqa: ASYNC104 — close_connection_pair() re-raises this once both connections are handled
    if thread.is_alive():
        logger.warning(
            "aiosqlite background thread for %s did not exit within %.1fs",
            attr,
            CONNECTION_CLOSE_JOIN_TIMEOUT_SECONDS,
        )
    return None


def move_db_files(db_path: Path, target: Path) -> None:
    """Move a closed SQLite database to ``target``, replacing any database there.

    Its WAL goes along, since it can hold commits the main file doesn't have yet. The main file moves last, so
    calling this again finishes an interrupted move. SQLite rebuilds the ``-shm`` file.
    """
    wal = Path(f"{db_path}-wal")
    # With neither there, an interrupted move may have left this database's own WAL at the target.
    if target.exists() or wal.exists():
        delete_db_files(target)
    Path(f"{db_path}-shm").unlink(missing_ok=True)
    if wal.exists():
        wal.rename(f"{target}-wal")
    db_path.rename(target)


def delete_db_files(db_path: Path) -> None:
    """Delete a SQLite database file and its ``-wal``/``-shm`` sidecars, ignoring any that are missing.

    The main file goes last, so an interruption never leaves a WAL without the database it belongs to.
    """
    for suffix in ("-wal", "-shm", ""):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)
