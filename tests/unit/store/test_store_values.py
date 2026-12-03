"""Store-level value behavior shared by AsyncStore and its SyncStore facade: unreadable rows, misses, new files."""

import asyncio
import logging
import sqlite3
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import aiosqlite
import pytest

from hassette.store._helpers import SUPPORTED_SCHEMA_VERSION
from hassette.store.wrapper import AsyncStore


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[AsyncStore]:
    instance = AsyncStore(tmp_path / "store.db")
    await instance.initialize()
    try:
        yield instance
    finally:
        await instance.close()


def write_raw_row(db_path: Path, key: str, blob: bytes, expires_at: float | None = None) -> None:
    """Write a row's bytes directly, as a corrupted or externally written row would be."""
    conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        conn.execute("INSERT OR REPLACE INTO store_entries VALUES (?, ?, ?)", (key, blob, expires_at))
    finally:
        conn.close()


def row_count(db_path: Path) -> int:
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute("SELECT count(*) FROM store_entries").fetchone()[0]
    finally:
        conn.close()


class NoSchema:
    """A plain class pydantic has no schema for."""


async def test_reads_return_the_json_form(store: AsyncStore) -> None:
    await store.set("people", {"ann", "bob"})
    people = await store.get("people")
    assert isinstance(people, list)
    assert sorted(people, key=str) == ["ann", "bob"]


async def test_unreadable_row_raises_value_error_and_is_kept(store: AsyncStore) -> None:
    write_raw_row(store.db_path, "bad", b"\x80\x04pickled")

    with pytest.raises(ValueError, match="'bad'"):
        await store.get("bad", default="fallback")

    assert row_count(store.db_path) == 1


async def test_sync_unreadable_row_raises_value_error_and_is_kept(store: AsyncStore) -> None:
    write_raw_row(store.db_path, "bad", b"\x80\x04pickled")

    with pytest.raises(ValueError, match="'bad'"):
        await asyncio.to_thread(store.sync.get, "bad")

    assert row_count(store.db_path) == 1


async def test_get_or_set_on_unreadable_row_raises_without_calling_creator(store: AsyncStore) -> None:
    write_raw_row(store.db_path, "bad", b"not json")
    calls = 0

    async def creator() -> str:
        nonlocal calls
        calls += 1
        return "new"

    with pytest.raises(ValueError, match="'bad'"):
        await store.get_or_set("bad", creator)

    assert calls == 0
    assert row_count(store.db_path) == 1


async def test_sync_get_or_set_on_unreadable_row_raises_without_calling_creator(store: AsyncStore) -> None:
    write_raw_row(store.db_path, "bad", b"not json")
    calls = 0

    def creator() -> str:
        nonlocal calls
        calls += 1
        return "new"

    with pytest.raises(ValueError, match="'bad'"):
        await asyncio.to_thread(store.sync.get_or_set, "bad", creator)

    assert calls == 0


async def test_expired_unreadable_row_is_deleted_and_returns_default(store: AsyncStore) -> None:
    write_raw_row(store.db_path, "old", b"not json", expires_at=time.time() - 10)

    assert await store.get("old", default="fallback") == "fallback"
    assert row_count(store.db_path) == 0


async def test_get_or_set_miss_returns_the_stored_form(store: AsyncStore) -> None:
    """The first call returns what every later get() returns, not the creator's object."""

    async def creator() -> set[str]:
        return {"ann"}

    first = await store.get_or_set("people", creator)

    assert first == ["ann"]
    assert first == await store.get("people")


async def test_sync_get_or_set_miss_returns_the_stored_form(store: AsyncStore) -> None:
    first = await asyncio.to_thread(store.sync.get_or_set, "pair", lambda: (1, 2))

    assert first == [1, 2]


async def test_set_of_an_unserializable_value_raises_and_writes_nothing(store: AsyncStore) -> None:
    with pytest.raises(TypeError, match=r"key 'k'.*NoSchema"):
        await store.set("k", NoSchema())

    with pytest.raises(TypeError, match=r"key 'k'.*NoSchema"):
        await asyncio.to_thread(store.sync.set, "k", [NoSchema()])

    assert row_count(store.db_path) == 0


async def test_new_file_is_stamped_and_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    db_path = tmp_path / "app" / "store" / "store.db"
    instance = AsyncStore(db_path)
    with caplog.at_level(logging.INFO, logger="hassette.store.wrapper"):
        await instance.initialize()
    await instance.close()

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SUPPORTED_SCHEMA_VERSION == 1
    finally:
        conn.close()
    messages = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Created empty store")]
    assert messages == [f"Created empty store at {db_path}"]


async def test_concurrent_first_opens_of_a_shared_store_log_creation_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Instances sharing a store_key open the new file together; only the one that runs the DDL reports creating it."""
    db_path = tmp_path / "shared" / "store" / "store.db"
    instances = [AsyncStore(db_path) for _ in range(8)]
    with caplog.at_level(logging.INFO, logger="hassette.store.wrapper"):
        await asyncio.gather(*(instance.initialize() for instance in instances))
    await asyncio.gather(*(instance.close() for instance in instances))

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SUPPORTED_SCHEMA_VERSION
    finally:
        conn.close()
    messages = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Created empty store")]
    assert messages == [f"Created empty store at {db_path}"]


async def test_open_waits_out_a_busy_wal_switch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SQLite fails the WAL switch busy without waiting when instances open a new file together; the open retries."""
    real_execute = aiosqlite.Connection.execute
    busy_left = 3

    async def fail_busy() -> aiosqlite.Cursor:
        exc = sqlite3.OperationalError("database is locked")
        exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise exc

    def execute(self: aiosqlite.Connection, sql: str, *args: Any, **kwargs: Any) -> Any:
        nonlocal busy_left
        if sql == "PRAGMA journal_mode = WAL" and busy_left:
            busy_left -= 1
            return fail_busy()
        return real_execute(self, sql, *args, **kwargs)

    monkeypatch.setattr(aiosqlite.Connection, "execute", execute)
    instance = AsyncStore(tmp_path / "store.db")
    try:
        await instance.initialize()
        assert busy_left == 0
        await instance.set("k", 1)
        assert await instance.get("k") == 1
    finally:
        await instance.close()


async def test_cancelled_setup_releases_the_write_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancellation inside the creation transaction closes the connection, so the file isn't left write-locked."""
    db_path = tmp_path / "store.db"
    instance = AsyncStore(db_path)

    async def cancel_inside_transaction(*_args: object) -> bool:
        raise asyncio.CancelledError

    monkeypatch.setattr("hassette.store.wrapper.table_exists", cancel_inside_transaction)
    with pytest.raises(asyncio.CancelledError):
        await instance.initialize()

    conn = sqlite3.connect(db_path, timeout=0)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
    finally:
        conn.close()


async def test_reopening_an_existing_file_logs_nothing(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    db_path = tmp_path / "store.db"
    first = AsyncStore(db_path)
    await first.initialize()
    await first.close()
    caplog.clear()

    second = AsyncStore(db_path)
    with caplog.at_level(logging.INFO, logger="hassette.store.wrapper"):
        await second.initialize()
    await second.close()

    assert [r for r in caplog.records if r.getMessage().startswith("Created empty store")] == []


async def test_file_left_without_the_table_is_stamped_on_the_next_open(tmp_path: Path) -> None:
    """An earlier open that failed after SQLite created the file still ends with a stamped store."""
    db_path = tmp_path / "store.db"
    sqlite3.connect(db_path).close()
    assert db_path.exists()

    instance = AsyncStore(db_path)
    await instance.initialize()
    await instance.close()

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SUPPORTED_SCHEMA_VERSION
    finally:
        conn.close()
