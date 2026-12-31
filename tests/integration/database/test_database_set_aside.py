"""A ``hassette.db`` that is damaged or from a newer Hassette is set aside at startup, and a new one takes its place."""

import logging
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from hassette.core.database.migration_runner import read_user_version, run_migrations
from hassette.core.database.service import SET_ASIDE_SUFFIX, DatabaseService
from hassette.testing.config import LATEST_MIGRATION_VERSION
from hassette.utils.aiosqlite_utils import move_db_files
from tests.support.sql import sqlite_conn

PAGE_SIZE = 4096


def contents(path: Path) -> bytes | None:
    return path.read_bytes() if path.exists() else None


def write(path: Path, data: bytes) -> None:
    path.write_bytes(data)


def newer_database(path: Path) -> None:
    run_migrations(path)
    with sqlite_conn(path) as conn:
        conn.execute(f"PRAGMA user_version = {LATEST_MIGRATION_VERSION + 1}")


def garbage(path: Path) -> None:
    path.write_bytes(b"not a database" * 1000)


def damaged_schema(path: Path) -> None:
    """Keep the header, which holds the version, and overwrite the rest of the file."""
    run_migrations(path)
    size = path.stat().st_size
    with path.open("r+b") as file:
        file.seek(100)
        file.write(b"\xff" * (size - 100))


def damaged_before_migrations(path: Path) -> None:
    """Overwrite the first page after the header while a migration is still to be applied, so it finds the damage."""
    run_migrations(path, target=LATEST_MIGRATION_VERSION - 1)
    with path.open("r+b") as file:
        file.seek(100)
        file.write(b"\xff" * (PAGE_SIZE - 100))


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "hassette.db"


@pytest.mark.parametrize("make", [newer_database, garbage, damaged_schema, damaged_before_migrations])
async def test_unusable_database_is_set_aside(
    make, fresh_service: DatabaseService, db_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    make(db_path)
    before = contents(db_path)
    aside = Path(f"{db_path}{SET_ASIDE_SUFFIX}")

    with caplog.at_level(logging.WARNING):
        await fresh_service.on_initialize()
    try:
        async with fresh_service.db.execute("SELECT count(*) FROM executions") as cursor:
            assert tuple(await cursor.fetchone() or ()) == (0,)
    finally:
        await fresh_service.on_shutdown()

    assert read_user_version(db_path) == LATEST_MIGRATION_VERSION
    assert contents(aside) == before
    [warning] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert str(db_path) in warning
    assert str(aside) in warning


async def test_only_the_latest_copy_is_kept(fresh_service: DatabaseService, db_path: Path) -> None:
    aside = Path(f"{db_path}{SET_ASIDE_SUFFIX}")
    write(aside, b"older copy")
    write(Path(f"{aside}-wal"), b"older wal")
    garbage(db_path)
    before = contents(db_path)

    await fresh_service.on_initialize()
    await fresh_service.on_shutdown()

    assert contents(aside) == before
    assert contents(Path(f"{aside}-wal")) is None


async def test_commits_still_in_the_wal_move_along(fresh_service: DatabaseService, db_path: Path) -> None:
    newer_database(db_path)
    with sqlite_conn(db_path) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("INSERT INTO sessions (started_at, last_heartbeat_at, status) VALUES (1, 1, 'running')")
        conn.commit()
        # Copied while the connection is open, since closing it would move the commit into the main file.
        files = {suffix: contents(Path(f"{db_path}{suffix}")) or b"" for suffix in ("", "-wal")}
    for suffix, content in files.items():
        write(Path(f"{db_path}{suffix}"), content)

    # The real check reads the version over a connection whose close empties the WAL.
    with patch.object(fresh_service, "get_current_db_version", return_value=LATEST_MIGRATION_VERSION + 1):
        await fresh_service.on_initialize()
    await fresh_service.on_shutdown()

    with sqlite_conn(Path(f"{db_path}{SET_ASIDE_SUFFIX}")) as conn:
        assert conn.execute("SELECT count(*) FROM sessions").fetchone() == (1,)


def test_moving_again_after_an_interruption_keeps_the_wal(db_path: Path) -> None:
    target = Path(f"{db_path}{SET_ASIDE_SUFFIX}")
    write(db_path, b"main")
    write(Path(f"{db_path}-wal"), b"wal")
    write(target, b"older copy")
    rename = Path.rename

    def interrupted(self: Path, destination: Path | str) -> Path:
        if self == db_path:
            raise PermissionError("interrupted")
        return rename(self, destination)

    with patch.object(Path, "rename", interrupted), pytest.raises(PermissionError):
        move_db_files(db_path, target)
    move_db_files(db_path, target)

    assert contents(target) == b"main"
    assert contents(Path(f"{target}-wal")) == b"wal"


async def test_a_file_that_cannot_be_moved_fails_startup_and_stays(
    fresh_service: DatabaseService, db_path: Path
) -> None:
    newer_database(db_path)
    before = contents(db_path)
    with (
        patch("hassette.core.database.service.move_db_files", side_effect=PermissionError("read-only folder")),
        pytest.raises(RuntimeError, match="can't be moved"),
    ):
        await fresh_service.on_initialize()
    assert contents(db_path) == before


async def test_an_error_other_than_damage_leaves_the_file_alone(fresh_service: DatabaseService, db_path: Path) -> None:
    run_migrations(db_path)
    busy = sqlite3.OperationalError("database is locked")
    busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
    with (
        patch.object(fresh_service, "set_pragmas", side_effect=busy),
        pytest.raises(sqlite3.OperationalError, match="locked"),
    ):
        await fresh_service.on_initialize()
    await fresh_service.close_connections()
    assert contents(Path(f"{db_path}{SET_ASIDE_SUFFIX}")) is None
