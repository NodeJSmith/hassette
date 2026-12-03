# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: A user's own `data/` folder in the add-on config folder becomes Hassette's data_dir

Status: open
Recorded: 2026-12-03 (4542)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- docker/addon/Dockerfile
- src/hassette/core/database_snapshot.py

Issue:
Hassette takes whatever is at `/config/data` as its `data_dir` (`mkdir(exist_ok=True)`), walks the whole tree on every start and backup, and puts its store folders beside the user's files. The add-on runs as root, so an unlistable directory needs an I/O error; what remains is a slower walk and a mixed folder.

Why deferred:
The seed creates no `data/` folder, each add-on has its own fresh config folder, and peers (AppDaemon's `namespaces/`, HA's `.storage/`) keep state folders in the user's config folder with no such guard.

Recommended follow-up:
If a user reports Hassette's folders mixed into their own `data/`, add a docs sentence telling upgraders to move it first, or check for foreign content at start.

Acceptance criteria:
- A user with an existing `data/` folder is warned before Hassette starts using it.

## KI-002: A corrupt owned file fails every hot backup of the add-on until it is fixed

Status: open
Recorded: 2026-12-03 (4542)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- docs/pages/troubleshooting.md

Issue:
`write_snapshot` can't read a file that isn't a database, so `backup_pre.sh` exits 1 and the whole add-on, `/config` included, is left out of each backup until the refused file is fixed. The Store File Refused and Entity State File Refused sections don't say so.

Why deferred:
The failure is loud (the backup lists Hassette as failed and the log names the file), operating.md's "A backup lists Hassette as failed" covers an unreadable database file, and the behavior dates from spec 165.

Recommended follow-up:
If users report confusion, add a line to both refused-file sections linking "A backup lists Hassette as failed".

Acceptance criteria:
- The refused-file sections warn that add-on backups fail until a corrupt file is fixed.

## KI-003: With `apps.directory` set to the config folder, database writes trigger file-watcher events

Status: open
Recorded: 2026-12-03 (4542)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/config/config.py
- src/hassette/core/file_watcher.py

Issue:
The file watcher watches `apps.directory` and each `app_dir` recursively. If a user points one at `/config` itself, every WAL write under `data/` becomes a watcher event that runs the config comparison path. No reload loop was found.

Why deferred:
The add-on's default `apps/` excludes `data/`, the layout isn't known to be used, and the project prefers documenting narrow misuse over building machinery.

Recommended follow-up:
If someone reports watcher churn, exclude `data_dir` from the watched paths.

Acceptance criteria:
- Writes under `data_dir` never reach the file watcher, whatever `apps.directory` is.
