# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: A document whose records all fail to parse lingers unflagged

Status: open
Recorded: 2026-12-01 (4295)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/integration_store.py
- src/hassette/integration/integration.py

Issue:
`Integration._commit_declarations` decides "nothing stored" from memory, which holds only the records that parsed. When every record in an instance's document is skipped at load and the instance now declares nothing, it claims without writing, and the document stays in `hassette-state.db`, unflagged.

Why deferred:
Nothing is lost, each skipped record already logs a WARNING at load, and flagging it needs a per-instance skip set for a cosmetic case.

Recommended follow-up:
If lingering documents ever confuse a user, treat an instance with skipped records as refused for writes (the same change as refusing on a skipped record).

Acceptance criteria:
- An instance whose stored records all failed to parse is reported, not silently claimed.

## KI-002: Corruption reached only by a runtime write isn't turned into a refusal

Status: open
Recorded: 2026-12-01 (4295)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/integration_store.py

Issue:
Only `open()` classifies SQLite errors. Page damage the start-up load didn't reach fails the instance whose write reaches it with a raw `sqlite3.DatabaseError`, and the file isn't marked refused.

Why deferred:
The start-up load reads every document, so this needs damage that appears after start-up. The app cache behaves the same way, and the troubleshooting entry now covers the raw error.

Recommended follow-up:
If it shows up in practice, route `write_instance`'s `sqlite3.Error` through `classify_open_error` and move the store into its refused state.

Acceptance criteria:
- A corruption code from a runtime write refuses the file with one ERROR naming it.

## KI-003: A write still running when the shutdown drain times out can land after its caller saw a cancellation

Status: open
Recorded: 2026-12-01 (4295)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/database_write_queue.py

Issue:
When `WriteQueue.close()` times out its drain, the worker is cancelled mid-job and the caller's future is cancelled, but the statement already in aiosqlite's thread still commits. Memory and the Home Assistant publish never happen; the restart restores the committed value.

Why deferred:
Nothing is torn or lost (it matches spec 157 D10's commit-then-publish order), and waiting past the timeout would give up the bound that protects shutdown from a wedged job.

Recommended follow-up:
None unless a caller acts on a cancelled `set()` during shutdown.

Acceptance criteria:
- A caller that needs an exact outcome at shutdown gets one.

## KI-004: The table name has two owners

Status: open
Recorded: 2026-12-01 (4295)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/integration_store.py

Issue:
`ENTITIES_TABLE` feeds `check_file` and the startup load's table lookup, while `SCHEMA_DDL`, `UPSERT_SQL`, `DELETE_SQL` and `SELECT_ALL_SQL` name `entities` literally.

Why deferred:
A table rename is a stored-format change that would rewrite these lines and bump the version anyway, and the open-and-write tests catch a missed one.

Recommended follow-up:
Build the SQL from `ENTITIES_TABLE` if the table is ever renamed.

Acceptance criteria:
- The table name is defined once.
