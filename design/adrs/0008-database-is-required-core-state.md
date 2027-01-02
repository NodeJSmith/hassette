# ADR-0008: The database is a required part of hassette and holds observed data only

**Status:** Accepted (2026-12-31)
**Supersedes:** ADR-0001 (`0001-sqlite-command-executor-for-telemetry.md`)
**Relates to:** #2695 (#3282, #3283, #3284) · #4277 · #4298 · `design/specs/132-db-source-of-truth/design.md`
· `design/research/2026-11-19-persistence-model/research.md`

## Context

ADR-0001 added `hassette.db` so the web UI could show run history after a restart, and called what it
stored "operational telemetry". The file has since come to hold more than that: listener and job
registrations, app manifests, sessions, logs, API writes, near-misses and lifecycle history. The web UI,
the CLI and the companion integration all read it.

Two questions were left open, and the "telemetry" name answered both badly:

- **Can hassette run without it?** The code never offered an off switch, but `| None` wiring, names such as
  `telemetry_unavailable`, and the docs suggested the database was an add-on.
- **Can the file be thrown away?** Retention, the size limit and "delete it to fix it" all assume so. That
  stops being true as soon as the file holds something that exists nowhere else, such as the value of a
  switch an app declares.

## Decision

1. **The database is required.** No setting or production code path runs hassette without it; only the
   app test harness substitutes a double. A file that can't be opened stops startup, and one that can't be
   written for several health checks in a row ends the process. Failed or slow reads are still only a 503
   or an empty part of a response: that is resilience on an open database, not an optional one.
2. **`hassette.db` holds observed data only:** what hassette did or saw, and the registrations it derives
   from app code and config. All of it can be lost without changing what the apps do. A damaged or newer
   file is therefore set aside and replaced at startup instead of stopping hassette.
3. **Owned data gets its own file.** Data that originates in storage lives in `hassette-state.db`
   (app-declared entity values) or in an app instance's `store.db` (`self.store`). Recovery code never
   deletes, moves or recreates those files; the instances that need a refused file fail instead.
   Config overrides (#2768, not built) are the planned exception: they fall back to the file config.
4. **Names say "database".** "Telemetry" is kept for execution and observability data: the
   `/api/telemetry/...` routes, `hassette telemetry` and the wire models they return.

Two parts of ADR-0001 still hold and carry over. `hassette.db` is one SQLite file in WAL mode with a
single writer, and `CommandExecutor` is the one place that runs handlers and jobs and records the result.

## Consequences

- Readers can rely on the database existing. Spec 132 builds on this to serve app, job and service status
  from it instead of from process memory.
- A disk that is full or read-only stops automations, not just history. That is the cost of decision 1. It
  surfaces the fault through the exit code and the supervisor instead of leaving hassette running blind.
- Every new table needs a class in `TABLE_CLASSES` (`src/hassette/core/database/retention_targets.py`).
  None of the classes is "owned", so owned data has nowhere to go in this file.
- Backups can leave `hassette.db` out, and the add-on's do.

## Alternatives considered

- **Keep the database optional, with a null implementation.** Rejected: every reader would need a second
  path for "no database", for a mode nobody asked for.
- **Keep automations running when writes fail for good.** Rejected: hassette would run with no record of
  what it did, and the fault would show only in logs.
- **Put owned data in `hassette.db` with per-table rules.** Rejected: one corrupt page or one "delete it to
  fix it" would take app data along with the history. The persistence-model brief compares this, attached
  databases and separate files.
