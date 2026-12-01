# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: Add-on users can't remove a refused cache file, and a backup restore may bring it back refused

Status: open
Recorded: 2026-12-01 (4294)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- docs/pages/troubleshooting.md
- src/hassette/exceptions/storage.py

Issue:
On the Home Assistant add-on, `/data` is private, so a user can't delete a refused `cache.db`. The troubleshooting page offers restoring a Home Assistant backup of the add-on instead. That backup is a hot copy (the add-on's `backup_pre` snapshots only `hassette.db`), so a restored `cache.db` can itself be refused, and a backup taken after the damage carries the damage.

Why deferred:
This change isn't released on its own: it ships with the rest of the owned-state durability milestone, which includes the in-app reset (#4542). Add-on users never see a release without a way out.

Recommended follow-up:
#4542 updates the troubleshooting add-on paragraph and the `REFUSAL_SUGGESTIONS` text to name the reset action, and stops presenting a backup restore as the add-on's recovery path.

Acceptance criteria:
- An add-on user with a refused cache can clear it without shell access.
- The troubleshooting page names that action for the add-on.

## KI-002: The refusal-to-`FAILED` path is pinned in two halves, not end to end

Status: open
Recorded: 2026-12-01 (4294)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- tests/unit/cache/test_store_refusal.py

Issue:
`test_app_start_raises_the_refusal_and_cleanup_has_nothing_to_close` calls `App._framework_before_hooks()` directly. The lifecycle's handling of any init exception (`AppLifecycleService.initialize_instance`) is covered separately. No test runs a refused cache through the lifecycle to a `FAILED` instance.

Why deferred:
Both halves are pinned, and no planned work makes the lifecycle treat exception types differently.

Recommended follow-up:
Add a lifecycle-level test (two instances sharing a `cache_key` over a garbage file both end `FAILED` with `StoreRefusedError` as the cause) if a change starts classifying init exceptions (retry, degraded start).

Acceptance criteria:
- A lifecycle test pins that a refused cache leaves every instance sharing the file `FAILED`.

## KI-003: Exception `__module__` paths name the submodule after the package split

Status: open
Recorded: 2026-12-01 (4294)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/exceptions/__init__.py

Issue:
Tracebacks and `repr` show `hassette.exceptions.connection.EntityNotFoundError` rather than `hassette.exceptions.EntityNotFoundError`. The import path is unchanged.

Why deferred:
Nothing in src, wire or client reads the qualified name, and the project prefers clean breaks pre-v1.

Recommended follow-up:
If a user reports code or tooling that matches on the printed path, set `__module__ = "hassette.exceptions"` on the re-exported classes.

Acceptance criteria:
- No known consumer breaks on the qualified name.

## KI-004: A foreign SQLite file with a nonzero `user_version` is reported as `too_new`

Status: open
Recorded: 2026-12-01 (4294)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/cache/wrapper.py

Issue:
`_check_file` reads `user_version` before looking for `cache_entries`, so another program's database at a cache path is refused as `too_new` and the suggestion says to upgrade Hassette. The file is still never touched.

Why deferred:
It needs another program writing inside Hassette's data directory at a cache path.

Recommended follow-up:
If it happens, report `too_new` only when `cache_entries` exists.

Acceptance criteria:
- A foreign file with a nonzero `user_version` isn't diagnosed as written by a newer Hassette.

## KI-005: `SyncCache` trusts that `AsyncCache.initialize()` accepted the file

Status: open
Recorded: 2026-12-01 (4294)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/cache/sync.py

Issue:
`SyncCache._connect()` runs `WRITE_PRAGMAS`, including the header-rewriting `journal_mode`, with no check of its own. It doesn't recheck a file replaced or damaged under a running app.

Why deferred:
`AsyncCache.sync` only hands out a `SyncCache` after `initialize()` succeeds, and a mid-run swap leaves the async connections unchecked too, so a sync-only gate wouldn't close the case.

Recommended follow-up:
Add the version and probe check to `SyncCache._connect()` if `SyncCache` gains a constructor or use outside `AsyncCache`.

Acceptance criteria:
- No path constructs a `SyncCache` on an unchecked file.

## KI-006: The version gate runs once at open, not atomically with the first writes

Status: open
Recorded: 2026-12-01 (4294)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/cache/wrapper.py

Issue:
The checks and the pragmas/DDL are separate autocommit statements, and the gate runs only at open. An older Hassette running concurrently with a newer one on the same data directory won't refuse a file the newer one stamps after it opened it.

Why deferred:
Nothing stamps `user_version` until #4296, and two Hassette versions sharing a data directory at once isn't a supported setup.

Recommended follow-up:
#4296 revisits this if its migration makes concurrent versions realistic.

Acceptance criteria:
- #4296's design states whether old and new processes can share a data directory, and guards it if they can.
