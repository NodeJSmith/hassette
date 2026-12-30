"""Unit tests for hassette.store.wrapper.AsyncStore."""

import asyncio
import contextlib
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import patch

import pytest

import hassette.store
from hassette.store.sync import SyncStore
from hassette.store.wrapper import AsyncStore
from hassette.utils.aiosqlite_utils import stop_connection_sync
from tests.support.sql import SHRUNK_FRACTION, sqlite_disk_bytes

CONCURRENT_READERS = 5
STALE_READ_ROUNDS = 300
"""Enough rounds to fail reliably if ``_lookup`` ever leaves its SELECT open between worker-thread calls."""


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[AsyncStore]:
    """A freshly-initialized AsyncStore backed by a real SQLite file in tmp_path."""
    db_path = tmp_path / "store.db"
    instance = AsyncStore(db_path, default_ttl=None)
    await instance.initialize()
    try:
        yield instance
    finally:
        await instance.close()


async def test_initialize_creates_db_file(store: AsyncStore) -> None:
    """initialize() creates the SQLite file on disk."""
    assert store.db_path.exists()


async def test_initialize_sets_sync_facade(store: AsyncStore) -> None:
    """initialize() creates a SyncStore pointing at the same database file."""
    assert isinstance(store.sync, SyncStore)
    assert store.sync.db_path == store.db_path


async def test_set_and_get_round_trip(store: AsyncStore) -> None:
    """A value stored via set() is returned unchanged by get()."""
    await store.set("greeting", {"text": "hello", "count": 3})
    assert await store.get("greeting") == {"text": "hello", "count": 3}


async def test_get_returns_default_when_missing(store: AsyncStore) -> None:
    """get() returns the provided default when the key doesn't exist."""
    assert await store.get("missing", default="fallback") == "fallback"
    assert await store.get("missing") is None


async def test_get_returns_stored_none_without_deleting_entry(store: AsyncStore) -> None:
    """A stored ``None`` (JSON ``null``) round-trips as ``None``, not the default, and isn't evicted."""
    await store.set("flag", None)
    assert await store.get("flag", default="fallback") is None
    # A second get() confirms the first call did not delete the row as if it were corrupt.
    assert await store.get("flag", default="fallback") is None


async def test_set_with_no_ttl_uses_instance_default(tmp_path: Path) -> None:
    """set(ttl=None) falls back to the instance default_ttl and expires accordingly."""
    db_path = tmp_path / "store.db"
    instance = AsyncStore(db_path, default_ttl=1)
    await instance.initialize()
    try:
        await instance.set("k", "v")
        assert await instance.get("k") == "v"
        await asyncio.sleep(1.2)
        assert await instance.get("k") is None
    finally:
        await instance.close()


async def test_set_with_no_ttl_and_no_default_persists_indefinitely(store: AsyncStore) -> None:
    """set(ttl=None) with no instance default_ttl persists the value with no expiry."""
    await store.set("persistent", "value")
    await asyncio.sleep(0.05)
    assert await store.get("persistent") == "value"


async def test_set_ttl_expires_value(store: AsyncStore) -> None:
    """A value stored with a short ttl expires and get() returns None after it elapses."""
    await store.set("short-lived", "value", ttl=1)
    assert await store.get("short-lived") == "value"
    await asyncio.sleep(1.2)
    assert await store.get("short-lived") is None


async def test_expired_entry_cleanup_keeps_same_value_rewritten_in_between(store: AsyncStore) -> None:
    """A set() of the same value between get()'s read and its stale-row delete survives.

    The rewrite encodes to the same bytes, so only the new expires_at tells the rows apart.
    """
    base_time = 1_000_000.0
    original_delete_expired = store._delete_expired

    async def set_then_delete_expired(key: str, value_blob: bytes, expires_at: float | None) -> None:
        await store.set(key, "value", ttl=60)
        await original_delete_expired(key, value_blob, expires_at)

    with patch("hassette.store.wrapper.time") as mock_time:
        mock_time.time.return_value = base_time
        await store.set("key", "value", ttl=60)

        mock_time.time.return_value = base_time + 61
        with patch.object(store, "_delete_expired", side_effect=set_then_delete_expired):
            assert await store.get("key") is None

        assert await store.get("key") == "value"


async def test_set_ttl_zero_deletes_existing_and_does_not_store(store: AsyncStore) -> None:
    """set(key, value, ttl=0) deletes any existing entry and does not store the new value."""
    await store.set("key", "original")
    assert await store.get("key") == "original"

    await store.set("key", "new-value", ttl=0)
    assert await store.get("key") is None


async def test_get_or_set_ttl_zero_returns_json_form_without_storing(store: AsyncStore) -> None:
    """get_or_set with ttl=0 returns the creator's result as JSON and leaves no entry behind."""

    async def create() -> tuple[int, int]:
        return (1, 2)

    result = await store.get_or_set("key", create, ttl=0)

    assert result == [1, 2]
    assert await store.get("key", "missing") == "missing"


async def test_set_ttl_zero_deletes_existing_even_when_value_is_unserializable(store: AsyncStore) -> None:
    """ttl=0 deletes before serializing, so an unserializable value neither raises nor leaves the old entry."""
    await store.set("key", "original")

    await store.set("key", object(), ttl=0)
    assert await store.get("key") is None


async def test_set_default_ttl_zero_deletes_existing_even_when_value_is_unserializable(tmp_path: Path) -> None:
    """An effective default_ttl of 0 takes the same delete-before-serialize path as an explicit ttl=0."""
    instance = AsyncStore(tmp_path / "store.db", default_ttl=None)
    await instance.initialize()
    try:
        await instance.set("key", "original")
        instance.default_ttl = 0
        await instance.set("key", object())
        assert await instance.get("key") is None
    finally:
        await instance.close()


async def test_delete_removes_entry(store: AsyncStore) -> None:
    """delete() removes the entry so a subsequent get() returns None."""
    await store.set("key", "value")
    await store.delete("key")
    assert await store.get("key") is None


async def test_delete_is_a_no_op_for_missing_key(store: AsyncStore) -> None:
    """delete() on a nonexistent key does not raise."""
    await store.delete("never-existed")


async def test_get_or_set_calls_creator_on_miss(store: AsyncStore) -> None:
    """get_or_set() awaits the creator on a store miss and stores the result."""
    calls = 0

    async def creator() -> str:
        nonlocal calls
        calls += 1
        return "computed"

    result = await store.get_or_set("key", creator, ttl=60)
    assert result == "computed"
    assert calls == 1
    assert await store.get("key") == "computed"


async def test_get_or_set_does_not_call_creator_on_hit(store: AsyncStore) -> None:
    """get_or_set() returns the stored value without invoking creator when present."""
    await store.set("key", "already-stored")

    async def creator() -> str:
        raise AssertionError("creator should not be called on a store hit")

    result = await store.get_or_set("key", creator)
    assert result == "already-stored"


async def test_get_or_set_does_not_call_creator_on_stored_none(store: AsyncStore) -> None:
    """get_or_set() treats a stored ``None`` as a hit, not a miss.

    Regression test: ``get()`` returns ``None`` for both a missing key and a
    legitimately-stored ``None`` value, so ``get_or_set()`` must not use ``is not None``
    to detect a hit -- doing so would re-invoke creator and overwrite the store on
    every call.
    """
    await store.set("flag", None)

    async def creator() -> str:
        raise AssertionError("creator should not be called when None is the stored value")

    result = await store.get_or_set("flag", creator)
    assert result is None


@contextlib.asynccontextmanager
async def concurrent_readers(store: AsyncStore) -> AsyncIterator[None]:
    """Keep ``CONCURRENT_READERS`` tasks reading an unrelated key for the duration of the block."""

    async def read_forever() -> None:
        while True:
            await store.get("unrelated")

    await store.set("unrelated", "value")
    tasks = [asyncio.create_task(read_forever()) for _ in range(CONCURRENT_READERS)]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
    # A reader that died early would leave the block running without the concurrency it needs.
    assert all(isinstance(result, asyncio.CancelledError) for result in results), results


async def test_get_sees_finished_set_while_other_reads_overlap(store: AsyncStore) -> None:
    """get() returns the value a finished set() wrote, however many other reads are in flight."""
    stale: list[tuple[int, object]] = []
    async with concurrent_readers(store):
        for i in range(STALE_READ_ROUNDS):
            await store.set("counter", i)
            value = await store.get("counter")
            if value != i:
                stale.append((i, value))
    assert stale == []


async def test_get_or_set_sees_finished_delete_while_other_reads_overlap(store: AsyncStore) -> None:
    """get_or_set() calls its creator after a finished delete(), however many other reads are in flight."""

    async def creator() -> str:
        return "created"

    stale: list[tuple[int, object]] = []
    async with concurrent_readers(store):
        for i in range(STALE_READ_ROUNDS):
            await store.set("key", "deleted")
            await store.delete("key")
            value = await store.get_or_set("key", creator)
            if value != "created":
                stale.append((i, value))
    assert stale == []


def insert_external_text_row(db_path: Path, key: str, value: bytes, expires_at: float | None) -> None:
    """Write a row whose value is TEXT, as an outside tool might; the store itself only writes BLOBs."""
    with contextlib.closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("INSERT INTO store_entries VALUES (?, CAST(? AS TEXT), ?)", (key, value, expires_at))


async def test_reading_an_undecodable_text_row_does_not_make_later_reads_stale(store: AsyncStore) -> None:
    """A row that isn't valid UTF-8 raises ValueError and leaves no read open to serve old values from."""
    insert_external_text_row(store.db_path, "bad", b"\xff", None)
    await store.set("key", "old")

    with pytest.raises(ValueError, match="bad"):
        await store.get("bad")

    await store.set("key", "new")
    assert await store.get("key") == "new"


async def test_expired_text_row_is_deleted_on_read(store: AsyncStore) -> None:
    """An expired row stored as TEXT is removed like any other expired row."""
    insert_external_text_row(store.db_path, "expired", b"1", 1.0)

    assert await store.get("expired") is None

    with contextlib.closing(sqlite3.connect(store.db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM store_entries").fetchone()[0] == 0


async def test_clear_removes_all_entries(store: AsyncStore) -> None:
    """clear() deletes all stored entries."""
    await store.set("a", 1)
    await store.set("b", 2)
    await store.clear()
    assert await store.get("a") is None
    assert await store.get("b") is None


def create_legacy_store_file(db_path: Path) -> None:
    """Create a store file the way an older release did, with ``auto_vacuum = NONE``."""
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA auto_vacuum = NONE")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE store_entries (key TEXT PRIMARY KEY, value BLOB NOT NULL, expires_at REAL)")
        assert conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 0


async def fill_and_clear(db_path: Path) -> tuple[int, int]:
    """Open the store, fill it with bulky rows, clear it, and return the on-disk size before and after the clear."""
    instance = AsyncStore(db_path, default_ttl=None)
    await instance.initialize()
    try:
        for i in range(200):
            await instance.set(f"key{i}", "x" * 4000)
        size_before = sqlite_disk_bytes(db_path)
        await instance.clear()
        return size_before, sqlite_disk_bytes(db_path)
    finally:
        await instance.close()


async def test_clear_shrinks_the_file_and_leaves_no_free_pages(tmp_path: Path) -> None:
    """clear() returns the disk space its delete freed, through normal initialization."""
    db_path = tmp_path / "store.db"
    size_before, size_after = await fill_and_clear(db_path)

    assert size_after < size_before * SHRUNK_FRACTION
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] == 0


async def test_clear_shrinks_a_file_created_with_auto_vacuum_none(tmp_path: Path) -> None:
    """A legacy store file created with ``auto_vacuum = NONE`` shrinks on clear() too."""
    db_path = tmp_path / "store.db"
    create_legacy_store_file(db_path)
    size_before, size_after = await fill_and_clear(db_path)

    assert size_after < size_before * SHRUNK_FRACTION


async def test_clear_succeeds_while_another_connection_blocks_the_wal_checkpoint(tmp_path: Path) -> None:
    """A reader holding a snapshot blocks WAL truncation; clear() still empties the store and returns."""
    db_path = tmp_path / "store.db"
    instance = AsyncStore(db_path, default_ttl=None)
    await instance.initialize()
    reader = sqlite3.connect(db_path, isolation_level=None)
    try:
        await instance.set("a", "value")
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM store_entries").fetchall()
        await instance.clear()
        assert await instance.get("a") is None
        # A completed TRUNCATE checkpoint leaves a zero-byte WAL, so a non-empty one proves the block.
        assert Path(f"{db_path}-wal").stat().st_size > 0  # noqa: ASYNC240
    finally:
        reader.close()
        await instance.close()


async def test_invalidate_deletes_multiple_keys(store: AsyncStore) -> None:
    """invalidate() deletes every listed key in one operation."""
    await store.set("a", 1)
    await store.set("b", 2)
    await store.set("c", 3)

    await store.invalidate("a", "b")

    assert await store.get("a") is None
    assert await store.get("b") is None
    assert await store.get("c") == 3


async def test_invalidate_with_no_keys_is_a_no_op(store: AsyncStore) -> None:
    """invalidate() with no arguments does not raise."""
    await store.invalidate()


def test_sync_before_initialize_raises_runtime_error(tmp_path: Path) -> None:
    """Reading .sync before initialize() raises the same RuntimeError as the connection properties."""
    uninitialized = AsyncStore(tmp_path / "store.db")
    with pytest.raises(RuntimeError, match="not initialized"):
        _ = uninitialized.sync


async def test_close_closes_both_connections(store: AsyncStore) -> None:
    """close() clears both connection references so further use raises RuntimeError."""
    await store.close()
    with pytest.raises(RuntimeError, match="not initialized"):
        _ = store._write_conn
    with pytest.raises(RuntimeError, match="not initialized"):
        _ = store._read_conn


async def test_close_handles_cancelled_error_and_still_closes_both(store: AsyncStore) -> None:
    """CancelledError during the first connection's close() must not skip the second.

    A leaked connection triggers Connection.__del__ ResourceWarning under
    filterwarnings=error and skips the clean WAL checkpoint (#923, #1900).
    """
    write_conn = store._write
    read_conn = store._read
    assert write_conn is not None
    assert read_conn is not None

    original_read_stop = read_conn.stop
    read_stop_called = False

    async def cancelled_write_close() -> None:
        raise asyncio.CancelledError()

    def tracking_read_stop() -> asyncio.Future[None] | None:
        nonlocal read_stop_called
        read_stop_called = True
        return original_read_stop()

    write_conn.close = cancelled_write_close  # pyright: ignore[reportAttributeAccessIssue]
    read_conn.stop = tracking_read_stop

    try:
        with pytest.raises(asyncio.CancelledError):
            await store.close()

        assert read_stop_called, "read connection must still be stopped when write close is cancelled"
        assert store._write is None
        assert store._read is None
    finally:
        stop_connection_sync(write_conn)


async def test_close_attempts_both_connections_and_raises_first_error(store: AsyncStore) -> None:
    """close() must not swallow a connection-close failure -- App.cleanup() relies on it
    propagating so the shutdown coordinator can record a FAILED outcome naming the cleanup instead of a
    clean teardown for a store that never confirmed it closed. Still attempts the
    second connection even though the first raised.
    """
    write_conn = store._write
    read_conn = store._read
    assert write_conn is not None
    assert read_conn is not None

    original_read_close = read_conn.close
    read_close_called = False

    async def failing_write_close() -> None:
        raise RuntimeError("write close boom")

    async def tracking_read_close() -> None:
        nonlocal read_close_called
        read_close_called = True
        await original_read_close()

    write_conn.close = failing_write_close  # pyright: ignore[reportAttributeAccessIssue]
    read_conn.close = tracking_read_close  # pyright: ignore[reportAttributeAccessIssue]

    try:
        with pytest.raises(RuntimeError, match="write close boom"):
            await store.close()

        assert read_close_called, "the read connection must still be closed despite the write connection failing"
        assert store._write is None
        assert store._read is None
    finally:
        # failing_write_close() replaced the real close() entirely, so the write connection's
        # background thread was never actually stopped -- do it here so the real aiosqlite
        # connection doesn't leak and fire an unraisable-exception warning from a later GC pass.
        stop_connection_sync(write_conn)


async def test_initialize_propagates_non_corruption_errors(tmp_path: Path) -> None:
    """A non-corruption sqlite3 error propagates unchanged, not as a refusal, and the file stays."""
    db_path = tmp_path / "store.db"
    db_path.write_bytes(b"placeholder")  # must pre-exist so the assertion proves it wasn't deleted

    instance = AsyncStore(db_path)

    async def raise_locked() -> None:
        raise sqlite3.OperationalError("database is locked")

    instance._setup = raise_locked  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        await instance.initialize()

    assert db_path.read_bytes() == b"placeholder"


async def test_initialize_propagates_original_error_when_cleanup_close_also_fails(tmp_path: Path) -> None:
    """A close() failure during non-corruption error cleanup must not mask the
    original sqlite3.Error -- it's suppressed (already logged inside close()) so
    the bare ``raise`` re-raises the error actually being handled, not the close failure.
    """
    db_path = tmp_path / "store.db"
    db_path.write_bytes(b"placeholder")

    instance = AsyncStore(db_path)

    async def raise_locked() -> None:
        raise sqlite3.OperationalError("database is locked")

    async def raise_on_close() -> None:
        raise RuntimeError("close also failed")

    instance._setup = raise_locked  # pyright: ignore[reportAttributeAccessIssue]
    instance.close = raise_on_close  # pyright: ignore[reportAttributeAccessIssue]

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        await instance.initialize()


def test_store_package_has_no_to_thread_calls() -> None:
    """Store package data methods use native aiosqlite, no to_thread wrapping."""
    package_dir = Path(hassette.store.__file__).parent
    for path in package_dir.glob("*.py"):
        content = path.read_text()
        assert "to_thread" not in content, f"{path} references to_thread; store must use native async I/O"
