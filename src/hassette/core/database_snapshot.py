"""Consistent single-file snapshots of hassette's owned-state files, and restoring them into place.

The owned files are ``data_dir / STATE_DB_FILENAME`` and each app's store file
(``data_dir / <store_key> / STORE_DIR_NAME / STORE_DB_FILENAME``). They run in WAL mode, so a file's committed state
can span the main file and ``-wal``; a plain file copy taken while hassette writes can capture the two at different
moments. A snapshot is written with SQLite's online backup API instead, which reads one consistent state while
writers continue. Each snapshot sits beside its live file (``snapshot_path_for``), under a name no backup exclude
pattern for the live file matches.

The Home Assistant add-on snapshots from its ``backup_pre`` hook and restores from its start glue, through
``hassette.core.database_snapshot_cli``'s ``snapshot`` and ``restore``
(design/specs/165-addon-owned-state-snapshots/design.md). The telemetry database is not owned state and is never
snapshotted.
"""

import contextlib
import glob
import os
import shutil
import sqlite3
import stat
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from hassette.core.integration_store import STATE_DB_FILENAME
from hassette.store.paths import STORE_DB_FILENAME, STORE_DIR_NAME
from hassette.utils.aiosqlite_utils import SQLITE_BUSY_TIMEOUT_MS, delete_db_files, read_only_uri

# A snapshot copy takes seconds, so a temp file this old belongs to a run that was killed, not a live writer.
STALE_TEMP_SECONDS = 3600

SNAPSHOT_INFIX = ".snapshot"
"""Inserted before a live file's suffix to name its snapshot: ``store.db`` -> ``store.snapshot.db``."""

ADDON_BACKUP_EXCLUDE = (
    "uv_cache",
    "hassette.db",
    "hassette.db-wal",
    "hassette.db-shm",
    STATE_DB_FILENAME,
    f"{STATE_DB_FILENAME}-wal",
    f"{STATE_DB_FILENAME}-shm",
    f"*/{STORE_DIR_NAME}/{STORE_DB_FILENAME}",
    f"*/{STORE_DIR_NAME}/{STORE_DB_FILENAME}-wal",
    f"*/{STORE_DIR_NAME}/{STORE_DB_FILENAME}-shm",
)
"""The ``backup_exclude`` list the Home Assistant add-on's ``hassette/config.yaml`` (in ``NodeJSmith/hassette-addon``)
must carry: the uv cache, the telemetry database and every live owned-state file, each with its sidecars. Nothing in
hassette reads it at runtime; it is the reference copy the tests pin, and the add-on repo copies it by hand
(hassette-addon issue #7).

Supervisor matches each pattern against a file's full path with ``PurePath.match``, so a pattern matches at any
depth, in both the add-on's data folder and its config folder. Snapshots must never match, or a backup would carry
no owned state. The patterns are exact names, so a user's own file is excluded only when it is named
``hassette-state.db*`` or sits at ``<dir>/store/store.db*`` (design/specs/167-addon-state-in-config/design.md, D5).
"""

CACHEDIR_TAG = "CACHEDIR.TAG"
CACHEDIR_TAG_SIGNATURE = b"Signature: 8a477f597d28d172789f06886806bc55"
"""The first bytes of a Cache Directory Tagging Specification tag file, as uv writes at its cache root."""


class SnapshotOutcome(StrEnum):
    WRITTEN = "written"
    NO_LIVE_FILE = "skipped, no live file"


class RestoreOutcome(StrEnum):
    RESTORED = "restored"
    LIVE_FILE_KEPT = "live file kept"
    NO_SNAPSHOT = "no snapshot"


@dataclass(frozen=True)
class OwnedFile:
    """One owned-state file and the snapshot beside it."""

    live: Path
    snapshot: Path


def snapshot_path_for(live: Path) -> Path:
    """The snapshot path for an owned live file: a sibling with ``SNAPSHOT_INFIX`` before the suffix."""
    return live.with_name(f"{live.stem}{SNAPSHOT_INFIX}{live.suffix}")


def owned_files_to_snapshot(data_dir: Path) -> list[OwnedFile]:
    """Every owned live file under ``data_dir`` that exists, paired with its snapshot path.

    Raises:
        OSError: a directory or file couldn't be checked; see ``find_in_store_dirs``.
    """
    candidates = [data_dir / STATE_DB_FILENAME, *find_in_store_dirs(data_dir, STORE_DB_FILENAME)]
    return [OwnedFile(live, snapshot_path_for(live)) for live in candidates if is_present(live)]


def owned_files_to_restore(data_dir: Path) -> list[OwnedFile]:
    """The state DB, plus every app store whose snapshot exists under ``data_dir``, by snapshot path.

    Only the two snapshot names ``snapshot_path_for`` produces are recognized, so a ``*.snapshot.db`` an app keeps
    in its own data is never restored over anything. The live file may be missing; that is what restore is for.

    Raises:
        OSError: a directory couldn't be listed; see ``find_in_store_dirs``.
    """
    state = data_dir / STATE_DB_FILENAME
    stores = find_in_store_dirs(data_dir, snapshot_path_for(Path(STORE_DB_FILENAME)).name)
    return [
        OwnedFile(state, snapshot_path_for(state)),
        *(OwnedFile(snapshot.with_name(STORE_DB_FILENAME), snapshot) for snapshot in stores),
    ]


def find_in_store_dirs(data_dir: Path, filename: str) -> Iterator[Path]:
    """Yield each ``<dir>/STORE_DIR_NAME/<filename>`` file under ``data_dir``, at any depth, in a stable order.

    A ``store_key`` can span several path segments, so the whole tree is walked. A direct child of ``data_dir``
    holding a ``CACHEDIR.TAG`` (the add-on's uv cache) is skipped; a tag any deeper is ignored, so a tool's cache
    marker inside an app's data can't drop that app's store from backups. Symlinked directories are not followed.

    ``os.walk`` treats an entry whose type can't be read (``DirEntry.is_dir()`` raising) as a file without calling
    ``onerror``, so such a directory's stores are skipped. That needs a filesystem whose directory listing omits
    entry types; the add-on's ext4 folders report them.

    Raises:
        OSError: a directory couldn't be listed (other than one that vanished mid-walk). Skipping it would leave
            its stores out of the backup silently, since backups exclude the live files.
    """
    for dirpath, dirnames, filenames in os.walk(data_dir, onerror=raise_walk_error):
        current = Path(dirpath)
        if current == data_dir:
            dirnames[:] = [name for name in dirnames if not is_tagged_cache_dir(current / name)]
        dirnames.sort()
        if current.name == STORE_DIR_NAME and current != data_dir and filename in filenames:
            yield current / filename


def raise_walk_error(error: OSError) -> None:
    """``os.walk``'s ``onerror``: fail the walk instead of skipping a directory it couldn't list.

    A directory removed between being listed and being descended into (an app clearing its data mid-backup) holds
    nothing to back up, so that case is skipped.
    """
    if isinstance(error, FileNotFoundError | NotADirectoryError):
        return
    raise error


def stat_or_none(path: Path, *, follow_symlinks: bool = True) -> os.stat_result | None:
    """``path``'s stat, or None when nothing is there.

    Unlike ``Path.exists()`` and ``Path.is_file()``, an I/O or permission error raises, so a file that can't be
    checked is never taken for a missing one.
    """
    try:
        return path.stat(follow_symlinks=follow_symlinks)
    except (FileNotFoundError, NotADirectoryError):
        return None


def is_present(path: Path) -> bool:
    """Whether ``path`` is a regular file, following symlinks; an I/O or permission error raises."""
    info = stat_or_none(path)
    return info is not None and stat.S_ISREG(info.st_mode)


def is_tagged_cache_dir(directory: Path) -> bool:
    """Whether ``directory`` holds a ``CACHEDIR.TAG`` file that starts with the specification's signature."""
    try:
        with (directory / CACHEDIR_TAG).open("rb") as tag:
            return tag.read(len(CACHEDIR_TAG_SIGNATURE)) == CACHEDIR_TAG_SIGNATURE
    except OSError:
        return False


def write_snapshot(db_path: Path, snapshot_path: Path) -> SnapshotOutcome:
    """Write a consistent copy of ``db_path`` to ``snapshot_path``. Safe while another process writes.

    The copy goes to a temp file of its own beside ``snapshot_path`` and is renamed into place, so
    ``snapshot_path`` is always either the previous snapshot or a complete new one. Writers that overlap (two
    backups racing) each rename their own complete copy, and the last rename wins. Temp files older than
    ``STALE_TEMP_SECONDS``, left by runs that were killed, are removed first.

    Returns:
        ``NO_LIVE_FILE`` when ``db_path`` doesn't exist (any previous snapshot is kept), ``WRITTEN`` otherwise.

    Raises:
        sqlite3.Error, OSError: the snapshot couldn't be written; any previous snapshot is untouched.
    """
    if not is_present(db_path):
        return SnapshotOutcome.NO_LIVE_FILE
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    remove_stale_temps(snapshot_path)
    fd, tmp_name = tempfile.mkstemp(dir=snapshot_path.parent, prefix=f"{snapshot_path.name}.", suffix=".tmp")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        # mode=ro so a database deleted between the check above and here raises instead of being created empty
        source = sqlite3.connect(read_only_uri(db_path), uri=True, timeout=SQLITE_BUSY_TIMEOUT_MS / 1000)
        try:
            target = sqlite3.connect(tmp_path)
            try:
                # The default pages=-1 copies in one step, so a concurrent commit can't restart the copy.
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()
        tmp_path.replace(snapshot_path)
    finally:
        # removes a partial copy after a failure; nothing is left to remove after the rename
        delete_db_files(tmp_path)
    return SnapshotOutcome.WRITTEN


def remove_stale_temps(snapshot_path: Path) -> None:
    """Delete ``write_snapshot`` temp files for ``snapshot_path`` old enough that no live writer owns them."""
    cutoff = time.time() - STALE_TEMP_SECONDS
    for tmp_path in snapshot_path.parent.glob(f"{glob.escape(snapshot_path.name)}.*.tmp"):
        with contextlib.suppress(FileNotFoundError):  # another writer's cleanup got there first
            if tmp_path.stat().st_mtime < cutoff:
                delete_db_files(tmp_path)


def restore_snapshot(db_path: Path, snapshot_path: Path) -> RestoreOutcome:
    """Copy ``snapshot_path`` to ``db_path`` when the live file is missing and a snapshot exists.

    A missing live file next to a snapshot means a restore happened, or an earlier restore was interrupted:
    Supervisor deletes the add-on's data folder before extracting a backup, and backups exclude the live files.
    A present live file is never replaced, because the snapshot stays on disk between backups and is older than
    it on every ordinary start.

    Leftover ``-wal``/``-shm`` files are deleted first: SQLite would replay a WAL left beside a replaced main file
    into it. The copy is fsynced before it is renamed into place and the directory after, so a power cut can't
    leave an empty file that counts as live and later gets snapshotted over the good copy. The snapshot is kept:
    until a backup writes a new one, it is the only copy.

    Raises:
        OSError: the copy failed, and the live file is still missing, so the next start tries again. Or the
            directory flush after the rename failed: the restored file stays in place and its content is already
            on disk, so a power cut can only undo the rename, leaving the live file missing for the next start.
    """
    if stat_or_none(db_path, follow_symlinks=False) is not None:
        return RestoreOutcome.LIVE_FILE_KEPT
    if not is_present(snapshot_path):
        return RestoreOutcome.NO_SNAPSHOT
    delete_db_files(db_path)  # the main file is missing, so this removes only stale -wal/-shm sidecars
    tmp_path = db_path.with_name(db_path.name + ".restore-tmp")
    try:
        shutil.copyfile(snapshot_path, tmp_path)
        with tmp_path.open("rb+") as tmp:
            os.fsync(tmp.fileno())
        tmp_path.replace(db_path)
        fsync_dir(db_path.parent)
    finally:
        tmp_path.unlink(missing_ok=True)
    return RestoreOutcome.RESTORED


def fsync_dir(directory: Path) -> None:
    """Flush ``directory``'s entries to disk, so a rename into it survives a power cut."""
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
