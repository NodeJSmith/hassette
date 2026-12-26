"""Command-line entry for the add-on's owned-state snapshot and restore steps.

Run by the add-on's ``backup_pre.sh`` and ``run.sh`` (design/specs/165-addon-owned-state-snapshots/design.md)::

    python -m hassette.core.owned_state_snapshot_cli snapshot <data_dir>
    python -m hassette.core.owned_state_snapshot_cli restore <data_dir>

Each prints one line per owned file with its outcome, and a failure line to stderr for each file that failed. A
failure doesn't stop the other files, but the exit code is 1 if any failed: ``backup_pre.sh`` then leaves the
add-on out of the backup, and ``run.sh`` halts the start, whose next attempt restores whatever is still missing.
"""

import sqlite3
import sys
from pathlib import Path

from whenever import Instant

from hassette.core.owned_state_snapshot import (
    RestoreOutcome,
    owned_files_to_restore,
    owned_files_to_snapshot,
    restore_snapshot,
    write_snapshot,
)

USAGE = "usage: python -m hassette.core.owned_state_snapshot_cli snapshot|restore <data_dir>"


def snapshot(data_dir: Path) -> int:
    """Snapshot every owned file under ``data_dir``; return 1 if any failed."""
    failed = False
    try:
        files = owned_files_to_snapshot(data_dir)
    except OSError as exc:
        print(f"couldn't list owned files under {data_dir}: {exc}", file=sys.stderr)
        return 1
    for owned in files:
        try:
            outcome = write_snapshot(owned.live, owned.snapshot)
        except (sqlite3.Error, OSError) as exc:
            print(f"couldn't snapshot {owned.live} to {owned.snapshot}: {exc}", file=sys.stderr)
            failed = True
            continue
        print(f"{owned.live}: {outcome}")
    if not files:
        print(f"No owned-state files under {data_dir} yet; nothing to snapshot")
    return 1 if failed else 0


def restore(data_dir: Path) -> int:
    """Restore each owned file under ``data_dir`` whose live file is missing; return 1 if any failed."""
    failed = False
    try:
        files = owned_files_to_restore(data_dir)
    except OSError as exc:
        print(f"couldn't list owned files under {data_dir}: {exc}", file=sys.stderr)
        return 1
    for owned in files:
        try:
            outcome = restore_snapshot(owned.live, owned.snapshot)
        except OSError as exc:
            print(f"couldn't restore {owned.live} from {owned.snapshot}: {exc}", file=sys.stderr)
            failed = True
            continue
        if outcome is not RestoreOutcome.RESTORED:
            print(f"{owned.live}: {outcome}")
            continue
        try:
            taken = Instant.from_timestamp(int(owned.snapshot.stat().st_mtime)).format_iso()
        except OSError as exc:
            # The file is already restored; only the age line is lost, so this isn't a failed restore.
            print(f"{owned.live}: {outcome}")
            print(f"couldn't read the snapshot time of {owned.snapshot}: {exc}", file=sys.stderr)
            continue
        print(f"{owned.live}: {outcome} from the snapshot taken {taken}")
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    """Run ``snapshot`` or ``restore`` from the command line and return the exit code."""
    command = COMMANDS.get(argv[0]) if len(argv) == 2 else None
    if command is None:
        print(USAGE, file=sys.stderr)
        return 2
    return command(Path(argv[1]))


COMMANDS = {"snapshot": snapshot, "restore": restore}

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
