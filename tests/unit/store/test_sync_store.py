"""Unit tests for hassette.store.sync.SyncStore."""

import asyncio
import contextlib
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import patch

import pytest

from hassette.store.sync import SyncStore
from hassette.store.wrapper import AsyncStore
from tests.support.sql import SHRUNK_FRACTION, sqlite_disk_bytes


@pytest.fixture
async def async_store(tmp_path: Path) -> AsyncIterator[AsyncStore]:
    """A real AsyncStore, initialized so the store_entries schema exists on disk.

    SyncStore does not create schema itself (that's AsyncStore.initialize()'s job) --
    tests exercise it via the .sync accessor of an initialized AsyncStore.
    """
    db_path = tmp_path / "store.db"
    instance = AsyncStore(db_path, default_ttl=None)
    await instance.initialize()
    try:
        yield instance
    finally:
        await instance.close()


@pytest.fixture
def sync_store(async_store: AsyncStore) -> SyncStore:
    """The SyncStore facade of an initialized AsyncStore."""
    return async_store.sync


def test_set_and_get_round_trip(sync_store: SyncStore) -> None:
    """A value stored via set() is returned unchanged by get()."""
    sync_store.set("greeting", {"text": "hello"})
    assert sync_store.get("greeting") == {"text": "hello"}


def test_get_returns_default_when_missing(sync_store: SyncStore) -> None:
    """get() returns the provided default when the key doesn't exist."""
    assert sync_store.get("missing", default="fallback") == "fallback"
    assert sync_store.get("missing") is None


def test_get_returns_stored_none_without_deleting_entry(sync_store: SyncStore) -> None:
    """A stored ``None`` (JSON ``null``) round-trips as ``None``, not the default, and isn't evicted."""
    sync_store.set("flag", None)
    assert sync_store.get("flag", default="fallback") is None
    # A second get() confirms the first call did not delete the row as if it were corrupt.
    assert sync_store.get("flag", default="fallback") is None


def test_set_ttl_zero_deletes_existing_and_does_not_store(sync_store: SyncStore) -> None:
    """set(key, value, ttl=0) deletes any existing entry and does not store the new value."""
    sync_store.set("key", "original")
    assert sync_store.get("key") == "original"

    sync_store.set("key", "new-value", ttl=0)
    assert sync_store.get("key") is None


def test_set_ttl_zero_deletes_existing_even_when_value_is_unserializable(sync_store: SyncStore) -> None:
    """ttl=0 deletes before serializing, so an unserializable value neither raises nor leaves the old entry."""
    sync_store.set("key", "original")

    sync_store.set("key", object(), ttl=0)
    assert sync_store.get("key") is None


def test_set_default_ttl_zero_deletes_existing_even_when_value_is_unserializable(async_store: AsyncStore) -> None:
    """An effective default_ttl of 0 takes the same delete-before-serialize path as an explicit ttl=0."""
    sync = SyncStore(async_store.db_path, default_ttl=None)
    sync.set("key", "original")

    zero_default = SyncStore(async_store.db_path, default_ttl=0)
    zero_default.set("key", object())
    assert sync.get("key") is None


def test_get_or_set_ttl_zero_returns_json_form_without_storing(sync_store: SyncStore) -> None:
    """get_or_set with ttl=0 returns the creator's result as JSON and leaves no entry behind."""
    result = sync_store.get_or_set("key", lambda: (1, 2), ttl=0)

    assert result == [1, 2]
    assert sync_store.get("key", "missing") == "missing"


def test_set_with_positive_ttl_expires_after_deadline(sync_store: SyncStore) -> None:
    """A value stored with a positive TTL is returned before expiry and absent after."""
    base_time = 1_000_000.0
    with patch("hassette.store._helpers.time") as mock_time:
        mock_time.time.return_value = base_time
        sync_store.set("key", "value", ttl=60)

        mock_time.time.return_value = base_time + 59
        assert sync_store.get("key") == "value"

        mock_time.time.return_value = base_time + 61
        assert sync_store.get("key") is None


def test_expired_entry_cleanup_keeps_same_value_rewritten_in_between(sync_store: SyncStore) -> None:
    """A set() of the same value between get()'s read and its stale-row delete survives.

    The rewrite encodes to the same bytes, so only the new expires_at tells the rows apart.
    """
    base_time = 1_000_000.0
    original_delete_expired = sync_store._delete_expired

    def set_then_delete_expired(key: str, value_blob: bytes, expires_at: float | None) -> None:
        sync_store.set(key, "value", ttl=60)
        original_delete_expired(key, value_blob, expires_at)

    with patch("hassette.store._helpers.time") as mock_time:
        mock_time.time.return_value = base_time
        sync_store.set("key", "value", ttl=60)

        mock_time.time.return_value = base_time + 61
        with patch.object(sync_store, "_delete_expired", side_effect=set_then_delete_expired):
            assert sync_store.get("key") is None

        assert sync_store.get("key") == "value"


def test_default_ttl_applies_when_no_per_call_ttl(async_store: AsyncStore) -> None:
    """SyncStore uses the instance default_ttl when no per-call TTL is given."""
    sync = SyncStore(async_store.db_path, default_ttl=30)
    base_time = 1_000_000.0
    with patch("hassette.store._helpers.time") as mock_time:
        mock_time.time.return_value = base_time
        sync.set("key", "value")

        mock_time.time.return_value = base_time + 29
        assert sync.get("key") == "value"

        mock_time.time.return_value = base_time + 31
        assert sync.get("key") is None


def test_delete_removes_entry(sync_store: SyncStore) -> None:
    """delete() removes the entry so a subsequent get() returns None."""
    sync_store.set("key", "value")
    sync_store.delete("key")
    assert sync_store.get("key") is None


def test_get_or_set_calls_creator_on_miss(sync_store: SyncStore) -> None:
    """get_or_set() calls the sync creator on a miss and stores the result."""
    calls = 0

    def creator() -> str:
        nonlocal calls
        calls += 1
        return "computed"

    result = sync_store.get_or_set("key", creator)
    assert result == "computed"
    assert calls == 1
    assert sync_store.get("key") == "computed"


def test_get_or_set_does_not_call_creator_on_hit(sync_store: SyncStore) -> None:
    """get_or_set() returns the stored value without invoking creator when present."""
    sync_store.set("key", "already-stored")

    def creator() -> str:
        raise AssertionError("creator should not be called on a store hit")

    result = sync_store.get_or_set("key", creator)
    assert result == "already-stored"


def test_get_or_set_does_not_call_creator_on_stored_none(sync_store: SyncStore) -> None:
    """get_or_set() treats a stored ``None`` as a hit, not a miss.

    Regression test: ``get()`` returns ``None`` for both a missing key and a
    legitimately-stored ``None`` value, so ``get_or_set()`` must not use ``is not None``
    to detect a hit -- doing so would re-invoke creator and overwrite the store on
    every call.
    """
    sync_store.set("flag", None)

    def creator() -> str:
        raise AssertionError("creator should not be called when None is the stored value")

    result = sync_store.get_or_set("flag", creator)
    assert result is None


def test_clear_removes_all_entries(sync_store: SyncStore) -> None:
    """clear() deletes all stored entries."""
    sync_store.set("a", 1)
    sync_store.set("b", 2)
    sync_store.clear()
    assert sync_store.get("a") is None
    assert sync_store.get("b") is None


def create_legacy_store_file(db_path: Path) -> None:
    """Create a store file the way an older release did, with ``auto_vacuum = NONE``."""
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA auto_vacuum = NONE")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE store_entries (key TEXT PRIMARY KEY, value BLOB NOT NULL, expires_at REAL)")
        assert conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 0


def fill_and_clear(sync_store: SyncStore, db_path: Path) -> tuple[int, int]:
    """Fill `sync_store` with bulky rows, clear it, and return the on-disk size before and after the clear."""
    for i in range(200):
        sync_store.set(f"key{i}", "x" * 4000)
    size_before = sqlite_disk_bytes(db_path)
    sync_store.clear()
    return size_before, sqlite_disk_bytes(db_path)


async def test_clear_shrinks_the_file_and_leaves_no_free_pages(tmp_path: Path) -> None:
    """clear() returns the disk space its delete freed."""
    db_path = tmp_path / "store.db"
    instance = AsyncStore(db_path, default_ttl=None)
    await instance.initialize()
    await instance.close()
    sync_store = SyncStore(db_path)

    size_before, size_after = await asyncio.to_thread(fill_and_clear, sync_store, db_path)

    assert size_after < size_before * SHRUNK_FRACTION
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] == 0


async def test_clear_shrinks_a_file_created_with_auto_vacuum_none(tmp_path: Path) -> None:
    """A legacy store file created with ``auto_vacuum = NONE`` shrinks on clear() too."""
    db_path = tmp_path / "store.db"
    create_legacy_store_file(db_path)
    sync_store = SyncStore(db_path)

    size_before, size_after = await asyncio.to_thread(fill_and_clear, sync_store, db_path)

    assert size_after < size_before * SHRUNK_FRACTION


def test_invalidate_deletes_multiple_keys(sync_store: SyncStore) -> None:
    """invalidate() deletes every listed key in one operation."""
    sync_store.set("a", 1)
    sync_store.set("b", 2)
    sync_store.set("c", 3)

    sync_store.invalidate("a", "b")

    assert sync_store.get("a") is None
    assert sync_store.get("b") is None
    assert sync_store.get("c") == 3


async def test_get_raises_runtime_error_from_event_loop(sync_store: SyncStore) -> None:
    """Calling a SyncStore method from inside a running event loop raises RuntimeError."""
    with pytest.raises(RuntimeError, match="event loop"):
        sync_store.get("key")


async def test_set_raises_runtime_error_from_event_loop(sync_store: SyncStore) -> None:
    """set() raises RuntimeError when called from inside a running event loop."""
    with pytest.raises(RuntimeError, match="event loop"):
        sync_store.set("key", "value")


async def test_delete_raises_runtime_error_from_event_loop(sync_store: SyncStore) -> None:
    """delete() raises RuntimeError when called from inside a running event loop."""
    with pytest.raises(RuntimeError, match="event loop"):
        sync_store.delete("key")


async def test_clear_raises_runtime_error_from_event_loop(sync_store: SyncStore) -> None:
    """clear() raises RuntimeError when called from inside a running event loop."""
    with pytest.raises(RuntimeError, match="event loop"):
        sync_store.clear()


async def test_invalidate_raises_runtime_error_from_event_loop(sync_store: SyncStore) -> None:
    """invalidate() raises RuntimeError when called from inside a running event loop."""
    with pytest.raises(RuntimeError, match="event loop"):
        sync_store.invalidate("key")


async def test_get_or_set_raises_runtime_error_from_event_loop(sync_store: SyncStore) -> None:
    """get_or_set() raises RuntimeError when called from inside a running event loop."""
    with pytest.raises(RuntimeError, match="event loop"):
        sync_store.get_or_set("key", lambda: "value")
