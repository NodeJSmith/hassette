"""AsyncStore refuses a corrupt or too-new file in place instead of deleting it (#4294, #2748)."""

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from hassette.core.integration_store import STATE_DB_FILENAME
from hassette.core.owned_state_snapshot import snapshot_path_for
from hassette.exceptions import StoreRefusedError
from hassette.exceptions.storage import REFUSAL_SUGGESTIONS, StoreKind, StoreRefusalReason
from hassette.store._helpers import SUPPORTED_SCHEMA_VERSION
from hassette.store.paths import STORE_DB_FILENAME
from hassette.store.sync import SyncStore
from hassette.store.wrapper import AsyncStore
from hassette.utils.aiosqlite_utils import check_file, is_corruption
from hassette.web.auth.store import AUTH_DB_FILENAME
from tests.support.factories import make_bare_app
from tests.support.mock_hassette import make_mock_hassette

GARBAGE = b"not a valid sqlite database" * 10


def write_foreign_db(path: Path, *, user_version: int) -> None:
    """A valid SQLite file in rollback-journal mode with no ``store_entries`` table, stamped *user_version*."""
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE other (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO other (name) VALUES ('kept')")
        conn.execute(f"PRAGMA user_version = {user_version}")
        conn.commit()
    finally:
        conn.close()


def damage_schema_page(path: Path) -> None:
    """Overwrite the start of the schema b-tree on page 1, so the ``sqlite_master`` read reports SQLITE_CORRUPT."""
    data = bytearray(path.read_bytes())
    data[100:120] = b"\xff" * 20
    path.write_bytes(bytes(data))


async def refuse(path: Path) -> StoreRefusedError:
    store = AsyncStore(path)
    with pytest.raises(StoreRefusedError) as exc_info:
        await store.initialize()
    assert store._write is None
    assert store._read is None
    return exc_info.value


async def test_garbage_file_is_refused_as_corrupt_and_left_unchanged(tmp_path: Path) -> None:
    db_path = tmp_path / "store.db"
    db_path.write_bytes(GARBAGE)

    err = await refuse(db_path)

    assert err.reason == "corrupt"
    assert err.path == db_path
    assert err.found is None
    assert isinstance(err.__cause__, sqlite3.DatabaseError)
    assert err.__cause__.sqlite_errorname == "SQLITE_NOTADB"
    assert f"Refused to open app store database {db_path}: the file is corrupt or not a SQLite database" in str(err)
    assert "stop Hassette" in str(err)
    assert db_path.read_bytes() == GARBAGE


async def test_damaged_schema_is_refused_as_corrupt(tmp_path: Path) -> None:
    db_path = tmp_path / "store.db"
    store = AsyncStore(db_path)
    await store.initialize()
    await store.set("k", "v")
    await store.close()
    damage_schema_page(db_path)
    damaged = db_path.read_bytes()

    err = await refuse(db_path)

    assert err.reason == "corrupt"
    assert isinstance(err.__cause__, sqlite3.DatabaseError)
    assert err.__cause__.sqlite_errorname == "SQLITE_CORRUPT"
    assert db_path.read_bytes() == damaged


async def test_too_new_file_is_refused_and_its_rows_stay_readable(tmp_path: Path) -> None:
    db_path = tmp_path / "store.db"
    store = AsyncStore(db_path)
    await store.initialize()
    await store.set("k", "v")
    await store.close()
    conn = sqlite3.connect(db_path)
    conn.execute(f"PRAGMA user_version = {SUPPORTED_SCHEMA_VERSION + 1}")
    conn.close()

    err = await refuse(db_path)

    assert err.reason == "too_new"
    assert (err.found, err.supported) == (SUPPORTED_SCHEMA_VERSION + 1, SUPPORTED_SCHEMA_VERSION)
    expected = (
        f"Refused to open app store database {db_path}: "
        f"written by a newer Hassette (schema version {SUPPORTED_SCHEMA_VERSION + 1}; "
        f"this version reads up to {SUPPORTED_SCHEMA_VERSION})"
    )
    assert expected in str(err)
    assert "Upgrade Hassette" in str(err)
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT count(*) FROM store_entries").fetchone()[0] == 1
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SUPPORTED_SCHEMA_VERSION + 1
    finally:
        conn.close()


async def test_refused_file_gets_no_schema_or_journal_mode_write(tmp_path: Path) -> None:
    """The version check runs before the WAL pragma and the DDL, so a refused file gains neither."""
    db_path = tmp_path / "store.db"
    write_foreign_db(db_path, user_version=SUPPORTED_SCHEMA_VERSION + 1)

    await refuse(db_path)

    conn = sqlite3.connect(db_path)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert tables == {"other"}
        assert conn.execute("SELECT name FROM other").fetchall() == [("kept",)]
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        conn.close()


async def test_siblings_sharing_a_corrupt_file_each_refuse_it(tmp_path: Path) -> None:
    """Instances sharing a store_key each refuse the file; none deletes it out from under the others (#2748)."""
    db_path = tmp_path / "store.db"
    db_path.write_bytes(GARBAGE)

    first = await refuse(db_path)
    second = await refuse(db_path)

    assert first.reason == second.reason == "corrupt"
    assert db_path.read_bytes() == GARBAGE


async def test_existing_file_reopens_with_its_data(tmp_path: Path) -> None:
    db_path = tmp_path / "store.db"
    store = AsyncStore(db_path)
    await store.initialize()
    await store.set("k", {"kept": True})
    await store.close()

    reopened = AsyncStore(db_path)
    await reopened.initialize()
    try:
        assert await reopened.get("k") == {"kept": True}
    finally:
        await reopened.close()


async def test_both_connection_paths_set_synchronous_normal(tmp_path: Path) -> None:
    db_path = tmp_path / "store.db"
    store = AsyncStore(db_path)
    await store.initialize()
    try:
        async with store._write_conn.execute("PRAGMA synchronous") as cursor:
            row = await cursor.fetchone()
        assert row is not None
        assert row[0] == 1  # NORMAL
    finally:
        await store.close()

    conn = SyncStore(db_path)._connect()
    try:
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1
    finally:
        conn.close()


async def test_coded_non_corruption_error_propagates_raw_and_closes_both_connections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A BUSY error from the checks is an ordinary startup failure, never a corrupt refusal.

    Another connection holds an exclusive lock, so the real ``check_file``'s first read gets ``SQLITE_BUSY``.
    """
    db_path = tmp_path / "store.db"
    write_foreign_db(db_path, user_version=0)
    before = db_path.read_bytes()
    monkeypatch.setattr("hassette.store.wrapper.SQLITE_BUSY_TIMEOUT_SECONDS", 0.05)
    locker = sqlite3.connect(db_path, isolation_level=None)
    locker.execute("BEGIN EXCLUSIVE")
    store = AsyncStore(db_path)
    try:
        with pytest.raises(sqlite3.OperationalError, match="database is locked") as exc_info:
            await store.initialize()
    finally:
        locker.execute("ROLLBACK")
        locker.close()

    assert exc_info.value.sqlite_errorcode == sqlite3.SQLITE_BUSY  # pyright: ignore[reportAttributeAccessIssue]
    assert store._write is None
    assert store._read is None
    assert db_path.read_bytes() == before


async def test_corruption_after_the_checks_pass_is_still_a_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A corruption code from the pragmas or DDL, raised after the checks passed, refuses the file the same way."""
    db_path = tmp_path / "store.db"
    store = AsyncStore(db_path)

    async def check_then_fail_next_statement(*args: Any, **kwargs: Any) -> bool:
        has_table = await check_file(*args, **kwargs)

        async def raise_corrupt(*_args: object, **_kwargs: object) -> None:
            exc = sqlite3.DatabaseError("database disk image is malformed")
            exc.sqlite_errorcode = sqlite3.SQLITE_CORRUPT  # pyright: ignore[reportAttributeAccessIssue]
            raise exc

        store._write_conn.execute = raise_corrupt  # pyright: ignore[reportAttributeAccessIssue]
        return has_table

    monkeypatch.setattr("hassette.store.wrapper.check_file", check_then_fail_next_statement)
    with pytest.raises(StoreRefusedError) as exc_info:
        await store.initialize()

    assert exc_info.value.reason == "corrupt"
    assert store._write is None
    assert store._read is None


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (sqlite3.SQLITE_CORRUPT, True),
        (sqlite3.SQLITE_NOTADB, True),
        (sqlite3.SQLITE_CORRUPT_INDEX, True),
        (sqlite3.SQLITE_BUSY, False),
        (sqlite3.SQLITE_LOCKED, False),
        (sqlite3.SQLITE_FULL, False),
        (sqlite3.SQLITE_CANTOPEN, False),
        (sqlite3.SQLITE_IOERR_READ, False),
    ],
)
def test_is_corruption_classifies_by_primary_result_code(code: int, expected: bool) -> None:
    exc = sqlite3.DatabaseError("message text is ignored: database disk image is malformed")
    exc.sqlite_errorcode = code  # pyright: ignore[reportAttributeAccessIssue]
    assert is_corruption(exc) is expected


def test_is_corruption_is_false_for_an_error_sqlite_did_not_raise() -> None:
    assert not is_corruption(sqlite3.DatabaseError("file is not a database"))


async def test_app_start_raises_the_refusal_and_cleanup_has_nothing_to_close(tmp_path: Path) -> None:
    """The app-start failure path receives the refusal, and the later store close is a no-op."""
    hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
    app = make_bare_app(hassette=hassette)
    assert isinstance(app.store, AsyncStore)
    app.store.db_path.parent.mkdir(parents=True, exist_ok=True)
    app.store.db_path.write_bytes(GARBAGE)

    with pytest.raises(StoreRefusedError):
        await app._framework_before_hooks()
    await app.cleanup()

    assert app.store.db_path.read_bytes() == GARBAGE


@pytest.mark.parametrize(
    ("store", "live_name"),
    [("store", STORE_DB_FILENAME), ("entity_state", STATE_DB_FILENAME), ("auth", AUTH_DB_FILENAME)],
)
@pytest.mark.parametrize("reason", ["corrupt", "too_new"])
def test_refusal_suggestion_names_everything_to_delete(
    store: StoreKind, live_name: str, reason: StoreRefusalReason
) -> None:
    """Deleting only the main file leaves a -wal that SQLite replays. In the add-on, the next start restores the
    snapshot beside a deleted file, so the suggestion says that deleting it too is what starts empty (spec 167, D6).
    """
    suggestion = REFUSAL_SUGGESTIONS[(store, reason)]

    assert "-wal and -shm files" in suggestion
    assert f"restores the {snapshot_path_for(Path(live_name)).name} beside it" in suggestion
    assert "delete that too to start empty" in suggestion
