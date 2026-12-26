# GitHub Workflow Reference

Read this before filing an issue or triaging PR CI status.

## Issues

### Titles

Plain imperative description, no type prefixes (labels convey type).

- Bad: `[Bug] App reload broken`, `Feature - add States resource`, `Bug: file watcher crashes`
- Good: `Fix app reload on config change`, `Add States resource proxy`, `Prevent file watcher crash on missing file`

### Required labels

1. **Type** (exactly one): `type:bug`, `type:enhancement`, `type:documentation`, `type:CICD`
2. **Area** (at least one, unless cross-cutting) — where in the code to look:
   - `area:api` — HA REST/WebSocket API
   - `area:apps` — App lifecycle / AppHandler
   - `area:bus` — Event bus
   - `area:cli` — CLI commands and output (`src/hassette/cli/`)
   - `area:config` — Configuration / settings
   - `area:core` — Internal framework plumbing, not necessarily user-facing
   - `area:database` — Telemetry DB schema, migrations, retention
   - `area:scheduler` — Scheduler service
   - `area:testing` — Test infrastructure, coverage, test helpers
   - `area:ui` — Web UI / dashboard
   - `area:websocket` — WebSocket service
3. **Size** (one): `size:small` (< 1 hour), `size:medium` (a few hours), `size:large` (significant effort)

### Optional labels

- **Priority**: `priority:high` (blockers, data loss), `priority:low` (nice-to-haves)
- **Descriptors**: `good first issue`
- **Topic** — what kind of problem, cross-cutting areas. Multiple allowed, except `topic:architecture` and `topic:code-quality` are mutually exclusive (see `.claude/reference/clean-code-findings.md`):
  - `topic:a11y` — focus, keyboard navigation, screen readers
  - `topic:architecture` — module decomposition, coupling reduction, internal structure
  - `topic:cli` — hassette CLI commands (init, build, migrate)
  - `topic:code-quality` — pre-existing mechanical/hygiene findings from `/mine-clean-code`
  - `topic:codegen` — code/type generation pipelines, typed models from HA, schema export
  - `topic:concurrency` — semaphores, rate limiting, timeouts, task management
  - `topic:design-system` — visual tokens, theming, color scales, typography, spacing
  - `topic:dx` — app-author developer experience: API ergonomics, convenience methods, testing helpers
  - `topic:errors` — error handling, retries, error display, exception design
  - `topic:events` — event system design, signals, dispatch, filtering, backpressure
  - `topic:flaky-test` — tests that fail intermittently in CI (races, timing, nondeterminism)
  - `topic:lifecycle` — startup/shutdown sequences, state machines, readiness, cleanup
  - `topic:responsive` — mobile and responsive layout
  - `topic:telemetry` — observability, execution tracking, retention, statistics
- **Epic**: `epic:ha-addon` (add-on and monitoring UI), `epic:hacs` (custom integration for persistent entities/services)
- **Release**: `release:v1.0.0` — must ship before 1.0

Milestones are reserved for roadmap initiatives — see the Roadmap bullet in `CLAUDE.md`'s GitHub section.

### Flaky tests

Confirm a flake recurs across independent commits with `scripts/ci_flake_scan.py` before filing. Its issue gets `topic:flaky-test` and `area:testing` alongside the usual type, area and size labels, and its title must start with `Fix flaky <test name>`, using the test's function name or `Class::method`. The scanner matches failures to open `topic:flaky-test` issues by that name, so the title is what marks the flake as known. Closing the issue makes later recurrences show as new again.

### Body

Non-bug issues need at minimum **Description** (what and why) and **Acceptance Criteria** (checklist of done conditions). Bug reports focus on Steps to Reproduce, Expected Behavior, Actual Behavior, and version info; acceptance criteria may come later during triage.

YAML form templates in `.github/ISSUE_TEMPLATE/` enforce structure (`bug_report.yml`, `feature_request.yml`, `task.yml`, `documentation.yml`; `config.yml` disables blank issues and points questions to Discussions).

## PR checks: file size and duplicate code

**File size.** House-lint's `HSL102` fails any Python file over `max_lines` (`[tool.house-lint.rules.HSL102]` in `pyproject.toml`), in the pre-commit hook and in CI's `python` lint job. Split the file or move code out; don't suppress it with a pragma.

**Duplicate code.** A red `duplicate-code` check on a PR is always a real regression introduced by that PR. Fix it in-PR like any other required check. The job in `.github/workflows/lint.yml` has two kinds of step:

- **The new-code gate** (`Check duplicate code (new-code gate)`, PR events only) fails when the PR adds a 3rd+ copy of a code block. Python copies are found by house-lint's `HSL104`, frontend copies by `tools/check_duplicate_code.py` (the same detector, jscpd).
- **The backlog steps** (`Check Python duplicate code (full backlog)` and `Check frontend duplicate code (full backlog)`) track the already-triaged historical backlog. They don't run on PR events.

CI and the `check-duplicate-code` pre-push hook in `prek.toml` both run the gate through the `gates:duplicates` mise task; locally it diffs against `origin/HEAD`. A local pass can still disagree with CI; the comment above that hook lists when.

Fix a duplicate by extracting the shared code. To keep one on purpose:

- **Python:** put `# house-lint: ignore-next[HSL104] - <reason>` above the statement each reported copy starts in (above its decorators, if any). The pragma needs its own line, at that statement's indentation, and `HSL900 misplaced` means it's somewhere else. Files whose code is generated or repetitive by design are listed for `HSL104` under `[tool.house-lint.per-file-ignores]` in `pyproject.toml`. Moved code passes without either.
- **Frontend:** wrap the copy you're adding in `// jscpd:ignore-start - <reason>` / `// jscpd:ignore-end` (between JSX elements, `{/* jscpd:ignore-start - <reason> */}`). Moved or edited code passes without it.

See `[tool.house-lint]` in `pyproject.toml` and the module docstring of `tools/check_duplicate_code.py` for the full design.
