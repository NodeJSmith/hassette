"""Unit tests for the aiosqlite helpers.

For ``close_connection_pair()``'s cancellation contract, covers the two guarantees the helper
documents and that both call sites
(``AsyncStore.close()`` and ``DatabaseService.close_connections()``) depend on:

    - both connections are always attempted and cleared, even when cancellation arrives while
      the *first* connection's background thread is being joined
    - a cancelled close returns promptly: no long off-loop join, and no waiting on a worker thread
      that is stuck in the close itself
"""

import asyncio
import itertools
import logging
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiosqlite
import pytest

from hassette.utils.aiosqlite_utils import (
    CONNECTION_CLOSE_JOIN_TIMEOUT_SECONDS,
    STOP_JOIN_TIMEOUT_SECONDS,
    close_connection_pair,
    connect_daemon,
    execute_pragma_waiting,
)

ATTRS = ("_write", "_read")
STALL_LIMIT_SECONDS = 5.0
"""Longest a stalled open or close, or a wait on one, blocks, so a regression fails instead of hanging."""

logger = logging.getLogger("tests.aiosqlite_utils")


class FakeThread:
    """Stand-in for an ``aiosqlite.Connection`` background thread.

    ``join()`` records the timeout it was given so tests can assert *which* join ran, and can be
    told to raise ``CancelledError``. Raising from inside the callable is a faithful stand-in for
    cancellation arriving mid-join: ``concurrent.futures`` propagates ``BaseException`` from a
    worker callable to the awaiting coroutine, so ``await asyncio.to_thread(...)`` sees the exact
    same ``CancelledError`` it would see from a real cancellation.
    """

    def __init__(self, *, alive: bool = True, cancel_on_join: bool = False, wedged: bool = False) -> None:
        self.daemon = True
        self._alive = alive
        self._cancel_on_join = cancel_on_join
        self._wedged = wedged
        self.join_timeouts: list[float | None] = []

    def is_alive(self) -> bool:
        return self._alive

    def join(self, timeout: float | None = None) -> None:
        self.join_timeouts.append(timeout)
        if self._cancel_on_join:
            # One-shot: real cancellation is delivered once, not on every subsequent await.
            self._cancel_on_join = False
            raise asyncio.CancelledError
        if self._wedged:
            # A worker stuck on a long query outlives its join timeout.
            return
        self._alive = False


class FakeConnection:
    """Stand-in for an ``aiosqlite.Connection`` exposing only what the helper touches."""

    def __init__(self, *, close_raises: BaseException | None = None, thread: FakeThread | None = None) -> None:
        self._thread = thread if thread is not None else FakeThread(alive=False)
        self._close_raises = close_raises
        self.close_called = False
        self.stop_called = 0

    async def close(self) -> None:
        self.close_called = True
        if self._close_raises is not None:
            raise self._close_raises

    def stop(self) -> None:
        self.stop_called += 1


class StalledSqliteConnection:
    """Wraps a ``sqlite3.Connection`` whose ``close()`` blocks its thread until released, like a hung disk."""

    def __init__(self, conn: sqlite3.Connection | None, started: threading.Event, release: threading.Event) -> None:
        self._conn = conn
        self._started = started
        self._release = release

    def close(self) -> None:
        self._started.set()
        self._release.wait(STALL_LIMIT_SECONDS)
        if self._conn is not None:
            self._conn.close()


class FakeOwner:
    def __init__(self, write: FakeConnection | None, read: FakeConnection | None) -> None:
        self._write = write
        self._read = read


async def test_cancelled_join_still_closes_and_clears_second_connection() -> None:
    """Cancellation during the *join* must not abandon the second connection.

    The join runs after the close attempt, so a ``CancelledError`` escaping it skips both the
    attribute reset and the remaining connection -- leaking a connection whose ``__del__`` raises
    ``ResourceWarning`` and never checkpoints the WAL (#923, #1900).
    """
    write = FakeConnection(thread=FakeThread(alive=True, cancel_on_join=True))
    read = FakeConnection(thread=FakeThread(alive=True))
    owner = FakeOwner(write, read)

    with pytest.raises(asyncio.CancelledError):
        await close_connection_pair(owner, ATTRS, logger)

    assert read.stop_called == 1, "read connection must still be stopped when the write join is cancelled"
    assert write.stop_called >= 1, "a cancelled join must still force the worker thread to stop"
    assert write._thread.join_timeouts == [CONNECTION_CLOSE_JOIN_TIMEOUT_SECONDS, STOP_JOIN_TIMEOUT_SECONDS]
    assert owner._write is None
    assert owner._read is None


async def test_cancelled_close_skips_the_long_join() -> None:
    """A cancelled close falls back to the short synchronous stop, not the 5s off-loop join.

    Cancellation means the caller's shutdown deadline already expired. Because asyncio
    cancellation is edge-triggered, a subsequent ``await`` is not interrupted, so a long join here
    would silently overrun the caller's hook/cleanup budget.
    """
    write = FakeConnection(close_raises=asyncio.CancelledError(), thread=FakeThread(alive=True))
    read = FakeConnection(thread=FakeThread(alive=True))
    owner = FakeOwner(write, read)

    with pytest.raises(asyncio.CancelledError):
        await close_connection_pair(owner, ATTRS, logger)

    assert write.stop_called >= 1, "a cancelled close must still force the worker thread to stop"
    assert write._thread.join_timeouts == [STOP_JOIN_TIMEOUT_SECONDS], (
        "cancelled close must use the short blocking join, never the long off-loop join"
    )
    assert read.stop_called == 1
    assert owner._write is None
    assert owner._read is None


@pytest.mark.parametrize("stalled", [("_write",), ("_read",), ATTRS])
async def test_a_cancellation_interrupts_a_close_stuck_in_the_worker_thread(
    tmp_path: Path, stalled: tuple[str, ...]
) -> None:
    """A close stuck on the disk is abandoned when the caller is cancelled instead of being waited out.

    Uses real connections, because the wait being tested happens inside aiosqlite.
    """
    owner = SimpleNamespace()
    started = threading.Event()
    release = threading.Event()
    threads: list[threading.Thread] = []
    for attr in ATTRS:
        conn = await connect_daemon(tmp_path / "stalled.db")
        threads.append(conn._thread)
        if attr in stalled:
            conn._connection = StalledSqliteConnection(conn._connection, started, release)  # pyright: ignore[reportAttributeAccessIssue]
        setattr(owner, attr, conn)

    try:
        closing = asyncio.create_task(close_connection_pair(owner, ATTRS, logger))
        assert await asyncio.to_thread(started.wait, STALL_LIMIT_SECONDS), "the stuck close never started"
        start = time.monotonic()
        closing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await closing
        elapsed = time.monotonic() - start
    finally:
        release.set()
        for thread in threads:
            await asyncio.to_thread(thread.join, STALL_LIMIT_SECONDS)

    assert elapsed < STALL_LIMIT_SECONDS / 2, "the cancellation must not wait for the stuck close to finish"
    assert owner._write is None
    assert owner._read is None


@pytest.mark.parametrize("open_finished", [False, True], ids=["during_open", "before_result_delivered"])
async def test_a_cancelled_open_closes_the_sqlite_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, open_finished: bool
) -> None:
    """Cancelling ``connect_daemon()`` closes the connection its worker thread opens (#5042).

    The caller never receives the connection, so nothing else can close it. The cancellation can arrive while
    the worker is still opening the file, or after it has but before the event loop has seen the result.
    """
    started = threading.Event()
    release = threading.Event()
    opened = threading.Event()
    connections: list[sqlite3.Connection] = []
    workers: list[threading.Thread] = []
    real_connect = sqlite3.connect

    def gated_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        workers.append(threading.current_thread())
        started.set()
        release.wait(STALL_LIMIT_SECONDS)
        connection = real_connect(*args, **kwargs)
        connections.append(connection)
        opened.set()
        return connection

    monkeypatch.setattr(sqlite3, "connect", gated_connect)

    # check_same_thread=False lets the test probe the connection from its own thread.
    opening = asyncio.create_task(connect_daemon(tmp_path / "cancelled.db", check_same_thread=False))
    try:
        assert await asyncio.to_thread(started.wait, STALL_LIMIT_SECONDS), "the open never started"
        if open_finished:
            release.set()
            # Blocks the event loop on purpose, so it can't deliver the result before the cancellation.
            assert opened.wait(STALL_LIMIT_SECONDS), "the open never finished"
        opening.cancel()
        with pytest.raises(asyncio.CancelledError):
            await opening
    finally:
        release.set()
        # The queued close runs on the worker, so it's done once the worker has exited.
        for worker in workers:
            await asyncio.to_thread(worker.join, STALL_LIMIT_SECONDS)

    try:
        with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
            connections[0].execute("SELECT 1")
    finally:
        connections[0].close()


async def test_a_connection_dropped_without_closing_stops_its_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dropping an open connection unclosed still triggers aiosqlite's own cleanup, which ends its worker thread.

    The worker holds its last callable while it waits for the next, so if the open callable still referenced the
    connection, the connection would never be collected and its worker thread would never stop.
    """

    def untracked_connect(database: Path) -> aiosqlite.Connection:
        return aiosqlite.Connection(lambda: sqlite3.connect(database), iter_chunk_size=64)

    # The suite's resource tracker wraps aiosqlite.connect() and holds every open connection, so none is ever dropped.
    monkeypatch.setattr(aiosqlite, "connect", untracked_connect)

    conn = await connect_daemon(tmp_path / "dropped.db")
    worker = conn._thread

    with pytest.warns(ResourceWarning, match="deleted before being closed"):
        del conn

    await asyncio.to_thread(worker.join, STALL_LIMIT_SECONDS)
    assert not worker.is_alive()


async def test_clean_close_joins_with_the_long_timeout() -> None:
    """A clean close still joins a lingering worker thread off the event loop."""
    write = FakeConnection(thread=FakeThread(alive=True))
    read = FakeConnection(thread=FakeThread(alive=True))
    owner = FakeOwner(write, read)

    await close_connection_pair(owner, ATTRS, logger)

    assert write._thread.join_timeouts == [CONNECTION_CLOSE_JOIN_TIMEOUT_SECONDS]
    assert read._thread.join_timeouts == [CONNECTION_CLOSE_JOIN_TIMEOUT_SECONDS]
    assert owner._write is None
    assert owner._read is None


async def test_cancel_takes_precedence_over_a_non_cancel_error() -> None:
    """A non-cancel failure on the first connection never masks a later cancellation."""
    write = FakeConnection(close_raises=RuntimeError("write boom"))
    read = FakeConnection(close_raises=asyncio.CancelledError())
    owner = FakeOwner(write, read)

    with pytest.raises(asyncio.CancelledError):
        await close_connection_pair(owner, ATTRS, logger)

    assert owner._write is None
    assert owner._read is None


async def test_non_cancel_error_is_raised_after_both_connections_are_handled() -> None:
    """A close failure propagates, but only once the second connection has been closed too.

    Both callers record a ``FAILED`` shutdown outcome from the escaping exception; swallowing it would let a
    connection left in an unknown state be reported as a restart-safe teardown.
    """
    write = FakeConnection(close_raises=RuntimeError("write boom"))
    read = FakeConnection()
    owner = FakeOwner(write, read)

    with pytest.raises(RuntimeError, match="write boom"):
        await close_connection_pair(owner, ATTRS, logger)

    assert write.stop_called >= 1
    assert read.close_called
    assert owner._write is None
    assert owner._read is None


async def test_missing_connection_is_skipped_without_blocking_the_other() -> None:
    """A half-open owner (one connection never opened) still closes the one it has.

    Reachable whenever connection setup fails partway through.
    """
    read = FakeConnection(thread=FakeThread(alive=True))
    owner = FakeOwner(None, read)

    await close_connection_pair(owner, ATTRS, logger)

    assert read.close_called
    assert owner._read is None


async def test_already_exited_thread_is_not_joined() -> None:
    """No join is attempted when the worker thread has already exited."""
    write = FakeConnection(thread=FakeThread(alive=False))
    read = FakeConnection(thread=FakeThread(alive=False))
    owner = FakeOwner(write, read)

    await close_connection_pair(owner, ATTRS, logger)

    assert write._thread.join_timeouts == []
    assert read._thread.join_timeouts == []
    assert owner._write is None
    assert owner._read is None


async def test_wedged_thread_does_not_block_the_remaining_connection() -> None:
    """A worker still alive after its bounded join is abandoned, not waited on further.

    ``connect_daemon()`` makes these threads daemons precisely so a wedged one cannot block
    interpreter exit, so timing out here must not raise or strand the second connection.
    """
    write = FakeConnection(thread=FakeThread(alive=True, wedged=True))
    read = FakeConnection(thread=FakeThread(alive=True))
    owner = FakeOwner(write, read)

    await close_connection_pair(owner, ATTRS, logger)

    assert write._thread.join_timeouts == [CONNECTION_CLOSE_JOIN_TIMEOUT_SECONDS]
    assert write._thread.is_alive(), "the fake must still be wedged -- otherwise this tests nothing"
    assert read.close_called
    assert owner._write is None
    assert owner._read is None


def busy_error() -> sqlite3.OperationalError:
    exc = sqlite3.OperationalError("database is locked")
    exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
    return exc


class FakePragmaConn:
    """Stand-in connection whose ``execute()`` raises the queued errors in order, then succeeds."""

    def __init__(self, errors: list[sqlite3.OperationalError]) -> None:
        self.errors = errors
        self.calls = 0

    async def execute(self, _sql: str) -> None:
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)


async def test_execute_pragma_waiting_retries_a_busy_pragma_until_it_succeeds() -> None:
    conn = FakePragmaConn([busy_error(), busy_error()])
    await execute_pragma_waiting(conn, "PRAGMA journal_mode = WAL")  # pyright: ignore[reportArgumentType]
    assert conn.calls == 3


async def test_execute_pragma_waiting_raises_busy_once_the_budget_is_spent(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fake loop clock that moves 1 s per read keeps the test independent of real scheduling delays.

    The fake connection never yields to the loop, so the helper's first deadline check reads exactly one step past
    the start: the first busy error is always retried, and the 5 s budget runs out after a few more reads.
    """
    monkeypatch.setattr("hassette.utils.aiosqlite_utils.SQLITE_BUSY_TIMEOUT_SECONDS", 5.0)
    ticks = itertools.count()
    monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: float(next(ticks)))
    conn = FakePragmaConn([busy_error() for _ in range(10_000)])
    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        await execute_pragma_waiting(conn, "PRAGMA journal_mode = WAL")  # pyright: ignore[reportArgumentType]
    assert 1 < conn.calls < 10_000


@pytest.mark.parametrize("code", [None, sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_LOCKED])
async def test_execute_pragma_waiting_raises_other_errors_at_once(code: Any) -> None:
    exc = sqlite3.OperationalError("nope")
    exc.sqlite_errorcode = code
    conn = FakePragmaConn([exc])
    with pytest.raises(sqlite3.OperationalError, match="nope"):
        await execute_pragma_waiting(conn, "PRAGMA journal_mode = WAL")  # pyright: ignore[reportArgumentType]
    assert conn.calls == 1
