# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: A non-SQLite `cache/cache.db` under `/data` fails every add-on backup

Status: open
Recorded: 2026-12-02 (4297)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/database_snapshot.py

Issue:
Owned caches are found by name: any `<dir>/cache/cache.db` under `data_dir` is snapshotted. If an app writes a
non-SQLite file at exactly that path, its snapshot fails, and under D6 every backup of the add-on fails, `/config`
included, until the file is removed.

Why deferred:
The trigger is rare and the failure is loud: the add-on log names the file. Treating "file is not a database" as a
skip would also skip a genuinely corrupt hassette cache, which reopens the silent stale-backup outcome D6 prevents.

Recommended follow-up:
If a user reports it, find owned caches from the apps hassette knows about rather than by walking `data_dir`, or
tag hassette-created caches so the walk can tell them apart.

Acceptance criteria:
- A non-SQLite file at an app's `cache/cache.db` path that hassette didn't create no longer fails the backup.

## KI-002: A `backup_pre` killed mid-copy leaves a full-size temp file that the next hour's backups carry

Status: open
Recorded: 2026-12-02 (4297)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/database_snapshot.py

Issue:
`write_snapshot` copies into `<snapshot>.<random>.tmp` and renames it. If the hook is killed mid-copy, the temp file
stays. No backup exclude pattern matches it, and stale temps are removed only when they are over an hour old and the
same snapshot is written again, so a backup in that hour carries it.

Why deferred:
It wastes backup space but loses no data, and the next hook run past the hour removes it without anyone stepping in.

Recommended follow-up:
If it shows up in practice, add `*.snapshot.db.*.tmp` to the exclude list in the hassette-addon `backup_exclude`
follow-up.

Acceptance criteria:
- A backup taken after a killed hook doesn't carry the partial temp file.

## KI-003: The migration-only `rm -f` in `run.sh` can stop the start without the halt banner

Status: open
Recorded: 2026-12-02 (4297)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- docker/addon/run.sh

Issue:
`run.sh` runs under `set -e`, and the cleanup of the old `/data/backup/hassette-snapshot.db` (D4) has no `|| true` or
`addon_halt`. If `/data` refuses the delete, the start stops with `rm`'s error and no "HASSETTE CAN'T START" banner.

Why deferred:
It fires only when `/data` is already failing, in which case Hassette can't run anyway, and `rm`'s error is in the
log. The line is migration-only.

Recommended follow-up:
Remove the cleanup lines once no supported add-on version predates spec 165.

Acceptance criteria:
- `run.sh` no longer carries the `/data/backup` cleanup.
