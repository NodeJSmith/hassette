"""Tests for hassette.core.owned_state_snapshot and its CLI: snapshotting and restoring owned-state files (spec 165)."""

import errno
import os
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

import pytest

from hassette.core import owned_state_snapshot_cli
from hassette.core.owned_state_snapshot import (
    CACHEDIR_TAG,
    CACHEDIR_TAG_SIGNATURE,
    STALE_TEMP_SECONDS,
    OwnedFile,
    RestoreOutcome,
    SnapshotOutcome,
    owned_files_to_restore,
    owned_files_to_snapshot,
    restore_snapshot,
    snapshot_path_for,
    write_snapshot,
)
from hassette.core.owned_state_snapshot_cli import main

# Rows committed before the snapshot starts; every one must be in it.
COMMITTED_ROWS = 200
OVERLAPPING_WRITERS = 4
# A mirror of `backup_exclude` in NodeJSmith/hassette-addon's hassette/config.yaml, which Supervisor reads; keep the two
# in sync by hand. The tests below pin that it excludes every live owned file and sidecar and never a snapshot
# (design/specs/167-addon-state-in-config/design.md, D5).
ADDON_BACKUP_EXCLUDE = (
    "uv_cache",
    "hassette.db",
    "hassette.db-wal",
    "hassette.db-shm",
    "hassette.db.set-aside",
    "hassette.db.set-aside-wal",
    "hassette-state.db",
    "hassette-state.db-wal",
    "hassette-state.db-shm",
    "hassette-auth.db",
    "hassette-auth.db-wal",
    "hassette-auth.db-shm",
    "*/store/store.db",
    "*/store/store.db-wal",
    "*/store/store.db-shm",
)
# Where Supervisor sees the add-on's config folder, which holds data_dir (spec 167); it matches backup_exclude against
# this full host path with PurePath.match.
SUPERVISOR_CONFIG_FOLDER = PurePosixPath("/data/app_configs/0123abcd_hassette")
# Where Supervisor sees the add-on's private /data folder.
SUPERVISOR_DATA_FOLDER = PurePosixPath("/data/apps/data/0123abcd_hassette")


def create_db(path: Path, rows: int) -> None:
    """Create a closed WAL database holding ``rows`` rows in table ``t``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    conn.executemany("INSERT INTO t (v) VALUES (?)", [(f"row-{i}",) for i in range(rows)])
    conn.commit()
    conn.close()


def temp_files(snapshot: Path) -> list[Path]:
    """write_snapshot's temp files for ``snapshot`` still on disk."""
    return sorted(snapshot.parent.glob(f"{snapshot.name}.*.tmp"))


def query_one(path: Path, sql: str) -> object:
    """Run ``sql`` on a read-only connection to ``path`` and return the first column of its first row."""
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return conn.execute(sql).fetchone()[0]
    finally:
        conn.close()


def row_count(path: Path) -> int:
    count = query_one(path, "SELECT count(*) FROM t")
    assert isinstance(count, int)
    return count


def integrity(path: Path) -> object:
    return query_one(path, "PRAGMA integrity_check")


@pytest.fixture
def live_db(tmp_path: Path) -> tuple[Path, sqlite3.Connection]:
    """A WAL database with COMMITTED_ROWS rows held only in -wal by an open writer connection."""
    db = tmp_path / "hassette-state.db"
    writer = sqlite3.connect(db, check_same_thread=False)
    writer.execute("PRAGMA journal_mode = WAL")
    writer.execute("PRAGMA wal_autocheckpoint = 0")
    writer.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    writer.executemany("INSERT INTO t (v) VALUES (?)", [(f"row-{i}",) for i in range(COMMITTED_ROWS)])
    writer.commit()
    return db, writer


def test_snapshot_reads_commits_still_in_the_wal(live_db: tuple[Path, sqlite3.Connection], tmp_path: Path) -> None:
    db, writer = live_db
    snapshot = tmp_path / "backup" / "hassette-state.snapshot.db"
    try:
        assert Path(f"{db}-wal").stat().st_size > 0

        assert write_snapshot(db, snapshot) is SnapshotOutcome.WRITTEN
    finally:
        writer.close()

    # checked before anything opens the snapshot, which would create its own -wal
    assert not Path(f"{snapshot}-wal").exists()
    assert temp_files(snapshot) == []
    assert row_count(snapshot) == COMMITTED_ROWS
    assert integrity(snapshot) == "ok"


def test_snapshot_is_consistent_while_a_writer_commits(
    live_db: tuple[Path, sqlite3.Connection], tmp_path: Path
) -> None:
    db, writer = live_db
    snapshot = tmp_path / "hassette-state.snapshot.db"
    stop = threading.Event()

    def keep_writing() -> int:
        commits = 0
        while not stop.is_set():
            writer.execute("INSERT INTO t (v) VALUES ('concurrent')")
            writer.commit()
            commits += 1
        return commits

    with ThreadPoolExecutor(max_workers=1) as pool:
        writing = pool.submit(keep_writing)
        try:
            assert write_snapshot(db, snapshot) is SnapshotOutcome.WRITTEN
        finally:
            stop.set()
        writing.result(timeout=30)  # re-raises anything the writer hit
    final_rows = writer.execute("SELECT count(*) FROM t").fetchone()[0]
    writer.close()

    assert COMMITTED_ROWS <= row_count(snapshot) <= final_rows
    assert integrity(snapshot) == "ok"


def test_snapshot_skips_a_missing_database_and_keeps_the_previous_snapshot(tmp_path: Path) -> None:
    snapshot = tmp_path / "hassette-state.snapshot.db"
    snapshot.write_bytes(b"previous")

    assert write_snapshot(tmp_path / "hassette-state.db", snapshot) is SnapshotOutcome.NO_LIVE_FILE

    assert snapshot.read_bytes() == b"previous"
    assert not (tmp_path / "hassette-state.db").exists()


def test_snapshot_removes_only_stale_temp_files(live_db: tuple[Path, sqlite3.Connection], tmp_path: Path) -> None:
    """A killed run's old temp file is removed; a fresh one may belong to a live writer and is kept."""
    db, writer = live_db
    writer.close()
    snapshot = tmp_path / "hassette-state.snapshot.db"
    stale = snapshot.with_name(snapshot.name + ".killed.tmp")
    stale.write_bytes(b"half-written by a killed run")
    Path(f"{stale}-wal").write_bytes(b"stale")
    old = time.time() - STALE_TEMP_SECONDS - 60
    os.utime(stale, (old, old))
    live = snapshot.with_name(snapshot.name + ".live.tmp")
    live.write_bytes(b"another writer's copy in progress")

    assert write_snapshot(db, snapshot) is SnapshotOutcome.WRITTEN

    assert row_count(snapshot) == COMMITTED_ROWS
    assert not stale.exists()
    assert not Path(f"{stale}-wal").exists()
    assert live.exists()


def test_overlapping_writers_each_publish_a_complete_snapshot(
    live_db: tuple[Path, sqlite3.Connection], tmp_path: Path
) -> None:
    """Two backups racing must never publish a half-written file."""
    db, writer = live_db
    writer.close()
    snapshot = tmp_path / "hassette-state.snapshot.db"

    with ThreadPoolExecutor(max_workers=OVERLAPPING_WRITERS) as pool:
        results = list(pool.map(lambda _: write_snapshot(db, snapshot), range(OVERLAPPING_WRITERS)))

    assert results == [SnapshotOutcome.WRITTEN] * OVERLAPPING_WRITERS
    assert integrity(snapshot) == "ok"
    assert row_count(snapshot) == COMMITTED_ROWS
    assert temp_files(snapshot) == []


def test_failed_snapshot_keeps_the_previous_snapshot(tmp_path: Path) -> None:
    db = tmp_path / "hassette-state.db"
    db.write_bytes(b"this is not a database" * 100)
    snapshot = tmp_path / "hassette-state.snapshot.db"
    snapshot.write_bytes(b"previous")

    with pytest.raises(sqlite3.DatabaseError):
        write_snapshot(db, snapshot)

    assert snapshot.read_bytes() == b"previous"
    assert temp_files(snapshot) == []


def test_restore_copies_the_snapshot_when_the_database_is_missing(tmp_path: Path) -> None:
    source = tmp_path / "source.db"
    create_db(source, rows=3)
    snapshot = tmp_path / "backup" / "hassette-state.snapshot.db"
    write_snapshot(source, snapshot)
    db = tmp_path / "hassette-state.db"

    assert restore_snapshot(db, snapshot) is RestoreOutcome.RESTORED

    assert row_count(db) == 3
    assert snapshot.is_file()


def test_restore_deletes_stale_sidecars_before_placing_the_snapshot(tmp_path: Path) -> None:
    """SQLite replays a WAL left beside a replaced main file into it, so restore removes leftover sidecars."""
    source = tmp_path / "source.db"
    create_db(source, rows=3)
    snapshot = tmp_path / "hassette-state.snapshot.db"
    write_snapshot(source, snapshot)
    db = tmp_path / "hassette-state.db"
    Path(f"{db}-wal").write_bytes(b"stale wal")
    Path(f"{db}-shm").write_bytes(b"stale shm")

    assert restore_snapshot(db, snapshot) is RestoreOutcome.RESTORED

    assert not Path(f"{db}-wal").exists()
    assert not Path(f"{db}-shm").exists()
    assert row_count(db) == 3


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="names fds through /proc")
def test_restore_fsyncs_the_copy_before_the_rename_and_the_directory_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A power cut right after a restore must not leave an empty file that counts as live."""
    source = tmp_path / "source.db"
    create_db(source, rows=3)
    snapshot = tmp_path / "hassette-state.snapshot.db"
    write_snapshot(source, snapshot)
    db = tmp_path / "hassette-state.db"
    calls: list[str] = []
    real_fsync, real_replace = os.fsync, Path.replace

    def record_fsync(fd: int) -> None:
        target = Path(f"/proc/self/fd/{fd}").readlink()
        calls.append("fsync dir" if target.is_dir() else f"fsync {target.name}")
        real_fsync(fd)

    def record_replace(self: Path, target: Path) -> Path:
        calls.append(f"replace {self.name}")
        return real_replace(self, target)

    monkeypatch.setattr(os, "fsync", record_fsync)
    monkeypatch.setattr(Path, "replace", record_replace)

    assert restore_snapshot(db, snapshot) is RestoreOutcome.RESTORED

    tmp_name = "hassette-state.db.restore-tmp"
    assert calls == [f"fsync {tmp_name}", f"replace {tmp_name}", "fsync dir"]


def test_restore_never_replaces_an_existing_database(tmp_path: Path) -> None:
    db = tmp_path / "hassette-state.db"
    db.write_bytes(b"live")
    snapshot = tmp_path / "hassette-state.snapshot.db"
    snapshot.write_bytes(b"older snapshot")

    assert restore_snapshot(db, snapshot) is RestoreOutcome.LIVE_FILE_KEPT

    assert db.read_bytes() == b"live"


def test_restore_without_a_snapshot_does_nothing(tmp_path: Path) -> None:
    db = tmp_path / "hassette-state.db"

    assert restore_snapshot(db, tmp_path / "hassette-state.snapshot.db") is RestoreOutcome.NO_SNAPSHOT

    assert not db.exists()


def delete_live(db: Path) -> None:
    """Delete a live database and its sidecars, as a Supervisor restore leaves an excluded file."""
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db}{suffix}").unlink(missing_ok=True)


def snapshotted_lives(data_dir: Path) -> set[str]:
    """The owned live files a snapshot run would copy, relative to ``data_dir``."""
    return {file.live.relative_to(data_dir).as_posix() for file in owned_files_to_snapshot(data_dir)}


def tag_cache_dir(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / CACHEDIR_TAG).write_bytes(CACHEDIR_TAG_SIGNATURE + b"\n# a tool's cache\n")


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """A data_dir with the state and account DBs, a one-segment and a two-segment store key, and ``hassette.db``."""
    root = tmp_path / "data"
    create_db(root / "hassette-state.db", rows=1)
    create_db(root / "hassette-auth.db", rows=5)
    create_db(root / "lights" / "store" / "store.db", rows=2)
    create_db(root / "climate" / "upstairs" / "store" / "store.db", rows=3)
    create_db(root / "hassette.db", rows=4)
    return root


def excluded_from_addon_backup(path: PurePosixPath) -> bool:
    """Whether Supervisor leaves ``path`` out of an add-on backup, matching as ``_is_excluded_by_filter`` does."""
    return any(path.match(pattern) for pattern in ADDON_BACKUP_EXCLUDE)


def test_addon_backup_excludes_every_live_owned_file_and_no_snapshot(data_dir: Path) -> None:
    """A live file in a backup can be torn mid-write; a snapshot dropped from one leaves the backup with no state."""
    owned = owned_files_to_snapshot(data_dir)
    assert len(owned) == 4, "the fixture's state DB, account DB and two stores"
    host_dir = SUPERVISOR_CONFIG_FOLDER / "data"

    for file in owned:
        for suffix in ("", "-wal", "-shm"):
            live = host_dir / f"{file.live.relative_to(data_dir).as_posix()}{suffix}"
            assert excluded_from_addon_backup(live), live
        snapshot = host_dir / file.snapshot.relative_to(data_dir).as_posix()
        assert not excluded_from_addon_backup(snapshot), snapshot


@pytest.mark.parametrize("name", ["hassette.db", "hassette.db-wal", "hassette.db-shm", "uv_cache"])
def test_addon_backup_excludes_telemetry_and_the_uv_cache(name: str) -> None:
    """Both stay in the add-on's private /data: the database has no snapshot, and the cache refills."""
    assert excluded_from_addon_backup(SUPERVISOR_DATA_FOLDER / name)


@pytest.mark.parametrize(
    "path",
    ["hassette.toml", "apps/lights.py", "apps/data/notes.db", "apps/store.db", "apps/store/other.db", ".web_api_token"],
)
def test_addon_backup_keeps_user_files(path: str) -> None:
    """The patterns are exact names, so the user's own files in the config folder stay in the backup."""
    assert not excluded_from_addon_backup(SUPERVISOR_CONFIG_FOLDER / path)


def test_snapshot_enumerates_the_state_db_and_every_store_at_any_depth(data_dir: Path) -> None:
    owned = owned_files_to_snapshot(data_dir)

    assert {file.live.relative_to(data_dir).as_posix() for file in owned} == {
        "hassette-state.db",
        "hassette-auth.db",
        "lights/store/store.db",
        "climate/upstairs/store/store.db",
    }
    assert all(file.snapshot == snapshot_path_for(file.live) for file in owned)
    assert snapshot_path_for(data_dir / "x" / "store" / "store.db").name == "store.snapshot.db"
    assert snapshot_path_for(data_dir / "hassette-state.db").name == "hassette-state.snapshot.db"


def test_a_tagged_cache_dir_directly_under_data_dir_is_skipped(data_dir: Path) -> None:
    """The add-on's uv cache carries a CACHEDIR.TAG at /data/uv_cache; nothing beneath it is owned state."""
    create_db(data_dir / "uv_cache" / "store" / "store.db", rows=1)
    tag_cache_dir(data_dir / "uv_cache")

    lives = snapshotted_lives(data_dir)

    assert "uv_cache/store/store.db" not in lives


def test_a_tag_deeper_in_an_apps_data_does_not_drop_its_store(data_dir: Path) -> None:
    tag_cache_dir(data_dir / "climate" / "upstairs")

    lives = snapshotted_lives(data_dir)

    assert "climate/upstairs/store/store.db" in lives


def test_a_tag_file_without_the_signature_does_not_prune(data_dir: Path) -> None:
    (data_dir / "lights" / CACHEDIR_TAG).write_text("not a cache tag")

    lives = snapshotted_lives(data_dir)

    assert "lights/store/store.db" in lives


def test_restore_recognizes_only_known_snapshot_names(data_dir: Path) -> None:
    """An app's own ``*.snapshot.db`` is never restored over its neighbour."""
    (data_dir / "lights" / "store" / "store.snapshot.db").write_bytes(b"snapshot")
    (data_dir / "lights" / "store" / "readings.snapshot.db").write_bytes(b"an app's own file")
    (data_dir / "lights" / "store.snapshot.db").write_bytes(b"not inside a store dir")

    owned = owned_files_to_restore(data_dir)

    assert owned == [
        OwnedFile(data_dir / "hassette-state.db", data_dir / "hassette-state.snapshot.db"),
        OwnedFile(data_dir / "hassette-auth.db", data_dir / "hassette-auth.snapshot.db"),
        OwnedFile(data_dir / "lights" / "store" / "store.db", data_dir / "lights" / "store" / "store.snapshot.db"),
    ]


def test_snapshot_then_restore_brings_back_every_owned_file_and_not_telemetry(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A Supervisor restore empties /data and extracts everything but the excluded live files."""
    assert main(["snapshot", str(data_dir)]) == 0
    for live in [file.live for file in owned_files_to_snapshot(data_dir)] + [data_dir / "hassette.db"]:
        delete_live(live)
    capsys.readouterr()

    assert main(["restore", str(data_dir)]) == 0

    assert row_count(data_dir / "hassette-state.db") == 1
    assert row_count(data_dir / "hassette-auth.db") == 5
    assert row_count(data_dir / "lights" / "store" / "store.db") == 2
    assert row_count(data_dir / "climate" / "upstairs" / "store" / "store.db") == 3
    assert not (data_dir / "hassette.db").exists()
    assert not (data_dir / "hassette.snapshot.db").exists()
    out = capsys.readouterr().out
    assert out.count(": restored from the snapshot taken ") == 4


def test_restore_is_per_file_so_an_interrupted_restore_finishes_on_the_next_start(data_dir: Path) -> None:
    """One live file present (restored before an interruption) doesn't stop the rest being restored."""
    assert main(["snapshot", str(data_dir)]) == 0
    lights = data_dir / "lights" / "store" / "store.db"
    delete_live(lights)

    assert main(["restore", str(data_dir)]) == 0

    assert row_count(lights) == 2
    assert row_count(data_dir / "hassette-state.db") == 1


def test_restore_reports_each_files_outcome(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["restore", str(tmp_path)]) == 0
    assert f"{tmp_path / 'hassette-state.db'}: no snapshot" in capsys.readouterr().out


def test_restore_keeps_present_live_files(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["snapshot", str(data_dir)]) == 0
    capsys.readouterr()
    assert main(["restore", str(data_dir)]) == 0

    out = capsys.readouterr().out
    assert f"{data_dir / 'hassette-state.db'}: live file kept" in out
    assert f"{data_dir / 'lights' / 'store' / 'store.db'}: live file kept" in out


def test_snapshot_reports_each_file_written(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["snapshot", str(data_dir)]) == 0

    out = capsys.readouterr().out
    assert f"{data_dir / 'hassette-state.db'}: written" in out
    assert f"{data_dir / 'climate' / 'upstairs' / 'store' / 'store.db'}: written" in out


def test_one_failed_snapshot_fails_the_run_after_the_others_are_written(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Any failure fails backup_pre (D6), and the failure line names the file."""
    broken = data_dir / "lights" / "store" / "store.db"
    for suffix in ("-wal", "-shm"):
        Path(f"{broken}{suffix}").unlink(missing_ok=True)
    broken.write_bytes(b"this is not a database" * 100)

    assert main(["snapshot", str(data_dir)]) == 1

    err = capsys.readouterr().err
    assert f"couldn't snapshot {broken}" in err
    assert (data_dir / "hassette-state.snapshot.db").is_file()
    assert (data_dir / "climate" / "upstairs" / "store" / "store.snapshot.db").is_file()


def test_one_failed_restore_fails_the_run(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    main(["snapshot", str(data_dir)])
    state = data_dir / "hassette-state.db"
    delete_live(state)
    # a directory where the restore's temp file goes makes the copy fail
    (data_dir / "hassette-state.db.restore-tmp").mkdir()
    capsys.readouterr()

    assert main(["restore", str(data_dir)]) == 1

    assert f"couldn't restore {state}" in capsys.readouterr().err
    assert not state.exists()


@pytest.mark.parametrize("command", ["snapshot", "restore"])
def test_a_missing_data_dir_is_not_created_or_an_error(command: str, tmp_path: Path) -> None:
    """A fresh add-on install runs restore before hassette has created data_dir, inside a config folder the seed
    step must find empty; neither command may fail on it or create it (spec 167, Assumed).
    """
    data_dir = tmp_path / "absent"

    assert main([command, str(data_dir)]) == 0
    assert not data_dir.exists()


def test_an_empty_data_dir_has_nothing_to_snapshot(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["snapshot", str(tmp_path)]) == 0
    assert "nothing to snapshot" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [[], ["snapshot"], ["snapshot", "a", "b"], ["vacuum", "a"]])
def test_main_rejects_bad_arguments(argv: list[str]) -> None:
    assert main(argv) == 2


def test_module_entry_point_writes_and_restores(data_dir: Path) -> None:
    """The add-on's backup_pre.sh and run.sh call the module with `python -m`."""
    module = [sys.executable, "-m", "hassette.core.owned_state_snapshot_cli"]
    state = data_dir / "hassette-state.db"

    subprocess.run([*module, "snapshot", str(data_dir)], check=True, timeout=60)
    delete_live(state)
    subprocess.run([*module, "restore", str(data_dir)], check=True, timeout=60)

    assert row_count(state) == 1


@pytest.mark.parametrize("command", ["snapshot", "restore"])
def test_a_directory_that_cant_be_listed_fails_the_run(
    data_dir: Path, command: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Skipping it would leave its stores out of the backup silently, since backups exclude the live files."""
    assert main(["snapshot", str(data_dir)]) == 0
    capsys.readouterr()
    real_scandir = os.scandir
    unreadable = data_dir / "lights"

    def failing_scandir(path: str | os.PathLike[str]) -> Iterator[os.DirEntry[str]]:
        if Path(path) == unreadable:
            raise OSError(errno.EIO, "Input/output error", str(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", failing_scandir)

    assert main([command, str(data_dir)]) == 1

    assert f"couldn't list owned files under {data_dir}" in capsys.readouterr().err


def test_a_live_file_that_cant_be_checked_is_not_taken_for_missing(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An I/O error on the live file must not let restore copy a snapshot over it."""
    assert main(["snapshot", str(data_dir)]) == 0
    state = data_dir / "hassette-state.db"
    real_stat = Path.stat

    def failing_stat(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        if self == state:
            raise OSError(errno.EIO, "Input/output error", str(self))
        return real_stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", failing_stat)

    with pytest.raises(OSError, match="Input/output error"):
        restore_snapshot(state, data_dir / "hassette-state.snapshot.db")


def test_a_store_dir_removed_mid_walk_is_skipped(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An app clearing its data while a backup runs leaves nothing to back up there, so it isn't a failure."""
    real_scandir = os.scandir
    vanished = data_dir / "lights"

    def vanishing_scandir(path: str | os.PathLike[str]) -> Iterator[os.DirEntry[str]]:
        if Path(path) == vanished:
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", vanishing_scandir)

    lives = snapshotted_lives(data_dir)

    assert lives == {"hassette-state.db", "hassette-auth.db", "climate/upstairs/store/store.db"}


def test_a_snapshot_time_that_cant_be_read_still_reports_the_restore(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A failed age read after a restore loses only the age: the file counts as restored and later files restore."""
    assert main(["snapshot", str(data_dir)]) == 0
    state = data_dir / "hassette-state.db"
    lights = data_dir / "lights" / "store" / "store.db"
    delete_live(state)
    delete_live(lights)

    def restore_then_lose_the_snapshot(db_path: Path, snapshot_path: Path) -> RestoreOutcome:
        outcome = restore_snapshot(db_path, snapshot_path)
        if db_path == state:
            snapshot_path.unlink()  # the age read that follows now raises FileNotFoundError
        return outcome

    monkeypatch.setattr(owned_state_snapshot_cli, "restore_snapshot", restore_then_lose_the_snapshot)
    capsys.readouterr()

    assert main(["restore", str(data_dir)]) == 0

    captured = capsys.readouterr()
    assert f"{state}: restored\n" in captured.out
    assert f"couldn't read the snapshot time of {state.with_name('hassette-state.snapshot.db')}" in captured.err
    assert row_count(state) == 1
    assert row_count(lights) == 2
