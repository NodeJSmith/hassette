"""Integration tests for scripts/seed_db.py -- the deterministic telemetry DB seeder.

Covers, per design/specs/017-seed-db/design.md: the healthy scenario producing a non-empty
SQLite file, running a scenario twice producing identical query results, a dangling
executions.listener_id aborting the run via a real foreign key violation, a dangling
log_records.execution_id aborting the run via the post-seed consistency assertion, and all
named scenarios generating without errors. CLI queries against a seeded database are
documented as a manual verification step (see test_cli_queries_against_seeded_db) since they
require a running hassette instance. Lint and type checking are verified separately by
`prek -a`, not by a test in this file.

Most tests shell out to the real CLI entry point (`uv run python scripts/seed_db.py ...`),
matching the exact invocation documented in the design doc. The FK-violation and
consistency-assertion tests need to inject a deliberately broken scenario, which the CLI's
fixed `--scenario` choices don't allow -- those import `seed_db` and `seed_scenarios`
directly (the `scripts/` directory is on `pythonpath` per pyproject.toml) and call
`generate_scenario()` with a temporary scenario registered via `monkeypatch.setitem`.
"""

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
import seed_db
import seed_scenarios
from seed_scenarios.base import REFERENCE_INSTANT, ts
from whenever import Instant

from hassette.config.classes import instance_name_reason
from tests.support.factories import make_execution_record

REPO_ROOT = Path(__file__).resolve().parents[2]

ALL_SCENARIOS = (
    "healthy",
    "empty",
    "degraded",
    "error",
    "large-volume",
    "lifecycle",
    "adversarial",
    "mixed-instance",
)

_TABLES = (
    "sessions",
    "listeners",
    "scheduled_jobs",
    "executions",
    "log_records",
    "blocking_events",
    "listener_misses",
    "lifecycle_events",
    "counter_slices",
)

_NON_TIMESTAMP_REAL_COLUMNS = frozenset(
    {"debounce", "throttle", "duration", "duration_ms", "stall_duration_ms", "jitter"}
)
"""REAL columns holding a length of time, not a point in time."""

_ANCHOR = Instant.from_utc(2026, 6, 1, 8, 30)


def _seeded_timestamps(db_path: Path) -> list[float]:
    """Every non-null epoch timestamp in the database, found from the schema so new columns are covered.

    ``app_manifests.created_at``/``updated_at`` are TEXT and out of reach: scenarios don't seed
    them, the schema's default stamps the real write time, and nothing reads them.
    """
    conn = sqlite3.connect(db_path)
    try:
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return [
            row[0]
            for table in tables
            for _cid, column, column_type, *_rest in conn.execute(f'PRAGMA table_info("{table}")').fetchall()
            if column_type == "REAL" and column not in _NON_TIMESTAMP_REAL_COLUMNS
            for row in conn.execute(f'SELECT "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL')
        ]
    finally:
        conn.close()


def _run_seed_script(scenario: str, output: Path, *extra_args: str) -> subprocess.CompletedProcess[str]:
    """Invoke the seed script exactly as documented in the design doc's acceptance criteria."""
    return subprocess.run(
        ["uv", "run", "python", "scripts/seed_db.py", "--scenario", scenario, "--output", str(output), *extra_args],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        timeout=60,
    )


def _connect_seeded(scenario: str, tmp_path: Path) -> sqlite3.Connection:
    """Seed ``scenario`` into a fresh database under ``tmp_path``, assert the run succeeded, and open it."""
    output = tmp_path / "test.db"
    result = _run_seed_script(scenario, output)
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    return sqlite3.connect(output)


@pytest.mark.parametrize("scenario", ALL_SCENARIOS)
def test_scenario_generates_file(scenario: str, tmp_path: Path):
    """All named scenarios generate without errors.

    ``empty`` is the one exception to "non-trivial data" -- it asserts a zero row count
    across all 6 tables instead, per the design doc's Edge Cases section.
    """
    output = tmp_path / "test.db"

    result = _run_seed_script(scenario, output)

    assert result.returncode == 0, f"seed script failed for scenario={scenario!r}:\n{result.stdout}\n{result.stderr}"
    assert output.exists()
    assert output.stat().st_size > 0

    conn = sqlite3.connect(output)
    try:
        counts = {table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in _TABLES}
    finally:
        conn.close()

    if scenario == "empty":
        assert all(count == 0 for count in counts.values()), counts
    else:
        assert counts["sessions"] > 0, counts
        assert counts["listeners"] > 0 or counts["scheduled_jobs"] > 0, counts
        assert counts["executions"] > 0, counts


@pytest.mark.parametrize("scenario", ALL_SCENARIOS)
def test_app_manifests_cover_all_listener_and_job_app_keys(scenario: str, tmp_path: Path):
    """Every scenario's ``app_manifests`` rows are a superset of its listener/job app_keys.

    Catches the exact regression class this design fixes: a scenario that adds listeners
    or scheduled jobs for an app but forgets the corresponding ``add_app_manifest()`` call,
    which would silently reproduce the "seeded DB has no visible apps" bug. ``empty`` has no
    app_keys anywhere, so the superset check holds trivially (both sides are empty sets).
    Framework-tier rows are excluded: framework components have no manifest.
    """
    output = tmp_path / "test.db"

    result = _run_seed_script(scenario, output)
    assert result.returncode == 0, f"seed script failed for scenario={scenario!r}:\n{result.stdout}\n{result.stderr}"

    conn = sqlite3.connect(output)
    try:
        manifest_keys = {row[0] for row in conn.execute("SELECT app_key FROM app_manifests")}
        listener_keys = {
            row[0] for row in conn.execute("SELECT DISTINCT app_key FROM listeners WHERE source_tier = 'app'")
        }
        job_keys = {
            row[0] for row in conn.execute("SELECT DISTINCT app_key FROM scheduled_jobs WHERE source_tier = 'app'")
        }
    finally:
        conn.close()

    missing = (listener_keys | job_keys) - manifest_keys
    assert not missing, f"scenario={scenario!r} has listeners/jobs with no app_manifests row: {missing}"


@pytest.mark.parametrize("scenario", ALL_SCENARIOS)
def test_lifecycle_events_lie_within_session_bounds_in_id_order(scenario: str, tmp_path: Path):
    """Every session's lifecycle rows sit inside [started_at, stopped_at], and ``id`` order matches ``ts`` order.

    ``id`` is the authoritative in-session order (migrations_sql/026.sql), so a seed that inserts rows out of
    time order, or after the session ended, would show a history no real run could produce.
    """
    conn = _connect_seeded(scenario, tmp_path)
    try:
        sessions = conn.execute("SELECT id, started_at, stopped_at FROM sessions").fetchall()
        for session_id, started_at, stopped_at in sessions:
            rows = conn.execute(
                "SELECT id, ts FROM lifecycle_events WHERE session_id = ? ORDER BY id", (session_id,)
            ).fetchall()
            stamps = [row_ts for _id, row_ts in rows]
            assert stamps == sorted(stamps), f"session {session_id} lifecycle rows are out of ts order: {stamps}"
            for row_ts in stamps:
                assert row_ts >= started_at, f"session {session_id} lifecycle row precedes session start"
                assert stopped_at is None or row_ts <= stopped_at, f"session {session_id} row after session stop"
    finally:
        conn.close()


@pytest.mark.parametrize("table", ["listeners", "scheduled_jobs", "executions", "log_records"])
def test_adversarial_scenario_has_framework_rows(table: str, tmp_path: Path):
    """``adversarial`` seeds framework rows in every tier- or author-filtered table, so ``source_tier=all``
    and ``author=all`` responses (the client-compat fixtures) carry framework rows too.
    """
    column = "author" if table == "log_records" else "source_tier"
    conn = _connect_seeded("adversarial", tmp_path)
    try:
        count = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {column} = 'framework'").fetchone()[0]
    finally:
        conn.close()

    assert count > 0, f"adversarial has no framework rows in {table}"


def test_mixed_instance_scenario_splits_running_and_failed_instances(tmp_path: Path):
    """``mixed-instance`` seeds two instances of ``split_brain`` where only instance 1 has
    error executions -- the telemetry shape behind ``ManifestStatus.DEGRADED``.
    """
    conn = _connect_seeded("mixed-instance", tmp_path)
    try:
        instance_names = {
            row[0]
            for row in conn.execute(
                "SELECT instance_name FROM listeners WHERE app_key = 'split_brain'"
                " UNION SELECT instance_name FROM scheduled_jobs WHERE app_key = 'split_brain'"
            )
        }
        status_by_instance = conn.execute(
            """
            SELECT COALESCE(l.instance_name, j.instance_name) AS instance_name, e.status, COUNT(*)
            FROM executions e
            LEFT JOIN listeners l ON e.listener_id = l.id
            LEFT JOIN scheduled_jobs j ON e.job_id = j.id
            WHERE COALESCE(l.app_key, j.app_key) = 'split_brain'
            GROUP BY 1, 2
            """
        ).fetchall()
    finally:
        conn.close()

    assert len(instance_names) == 2
    first, second = sorted(instance_names)
    statuses = {(name, status) for name, status, _count in status_by_instance}
    assert {status for name, status in statuses if name == first} == {"success"}
    assert {status for name, status in statuses if name == second} == {"error"}


@pytest.mark.parametrize("scenario", ALL_SCENARIOS)
def test_anchored_scenario_fits_the_24h_window_ending_at_the_anchor(scenario: str, tmp_path: Path):
    """Both bounds matter: scenarios offset forward from the reference instant, and ``ts()``
    also accepts negative offsets, so activity could overshoot either end of the window.
    """
    output = tmp_path / "test.db"

    seed_db.generate_scenario(scenario, output, tmp_path / "test.db.tmp", anchor=_ANCHOR)

    timestamps = _seeded_timestamps(output)
    if scenario == "empty":
        assert timestamps == []
        return
    assert timestamps, f"scenario={scenario!r} seeded no timestamps"
    assert min(timestamps) >= _ANCHOR.subtract(hours=24).timestamp()
    assert max(timestamps) <= _ANCHOR.timestamp()


def test_default_seed_starts_at_the_fixed_reference_instant(tmp_path: Path):
    """No anchor means the fixed instant, which client-compat fixtures and determinism rely on."""
    output = tmp_path / "test.db"

    seed_db.generate_scenario("healthy", output, tmp_path / "test.db.tmp")

    assert min(_seeded_timestamps(output)) == REFERENCE_INSTANT.timestamp()


def test_anchored_run_leaves_no_anchor_state_behind(tmp_path: Path):
    seed_db.generate_scenario("healthy", tmp_path / "test.db", tmp_path / "test.db.tmp", anchor=_ANCHOR)

    assert ts(0) == REFERENCE_INSTANT.timestamp()


def test_failed_anchored_run_leaves_no_anchor_state_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def _failing_scenario(_ctx: seed_scenarios.SeedContext) -> None:
        raise ValueError("scenario failed")

    monkeypatch.setitem(seed_db.SCENARIOS, "test_failing", _failing_scenario)

    with pytest.raises(ValueError, match="scenario failed"):
        seed_db.generate_scenario("test_failing", tmp_path / "test.db", tmp_path / "test.db.tmp", anchor=_ANCHOR)

    assert ts(0) == REFERENCE_INSTANT.timestamp()


def test_cli_anchor_accepts_an_iso_instant(tmp_path: Path):
    output = tmp_path / "test.db"

    result = _run_seed_script("healthy", output, "--anchor", _ANCHOR.format_iso())

    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    timestamps = _seeded_timestamps(output)
    assert min(timestamps) >= _ANCHOR.subtract(hours=24).timestamp()
    assert max(timestamps) <= _ANCHOR.timestamp()


def test_cli_anchor_accepts_now(tmp_path: Path):
    output = tmp_path / "test.db"
    before = Instant.now()

    result = _run_seed_script("healthy", output, "--anchor", "now")

    after = Instant.now()
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    timestamps = _seeded_timestamps(output)
    assert min(timestamps) >= before.subtract(hours=24).timestamp()
    assert max(timestamps) <= after.timestamp()


@pytest.mark.parametrize("value", ["yesterday", "2026-06-01T08:30:00"])
def test_cli_anchor_rejects_anything_but_now_or_an_instant_with_an_offset(value: str, tmp_path: Path):
    """A naive timestamp is rejected: it doesn't identify an instant."""
    output = tmp_path / "test.db"

    result = _run_seed_script("healthy", output, "--anchor", value)

    assert result.returncode == 2
    assert "is not 'now' or an ISO 8601 instant" in result.stderr
    assert not output.exists()


def test_healthy_scenario_generates_file(tmp_path: Path):
    """`uv run python scripts/seed_db.py --scenario healthy --output ...` exits 0 and
    produces a non-empty, queryable SQLite file.
    """
    output = tmp_path / "test.db"

    result = _run_seed_script("healthy", output)

    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert output.exists()
    assert output.stat().st_size > 0

    conn = sqlite3.connect(output)
    try:
        for table in _TABLES:
            count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if table == "blocking_events":
                assert count >= 1, f"{table} should have at least the healthy scenario's one blocking event"
            else:
                assert count > 0, f"{table} should be non-empty for the healthy scenario"
    finally:
        conn.close()


@pytest.mark.parametrize("scenario", ["healthy", "mixed-instance"])
def test_determinism(scenario: str, tmp_path: Path):
    """Running the same scenario twice produces identical `SELECT * ... ORDER BY id`
    results for all 6 tables. Compared at the SQL row level, not file bytes -- SQLite's
    internal page layout can differ even when the logical content is identical.
    """
    output_1 = tmp_path / "run1.db"
    output_2 = tmp_path / "run2.db"

    for output in (output_1, output_2):
        result = _run_seed_script(scenario, output)
        assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"

    conn_1 = sqlite3.connect(output_1)
    conn_2 = sqlite3.connect(output_2)
    try:
        for table in _TABLES:
            rows_1 = conn_1.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
            rows_2 = conn_2.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
            assert rows_1 == rows_2, f"table '{table}' differs between two runs of the same scenario"
    finally:
        conn_1.close()
        conn_2.close()


def test_print_summary_lines(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """The summary prints ``apps`` first, then every summary table except ``sessions``, with aligned counts."""
    output = tmp_path / "test.db"
    summary = {
        "sessions": 99,
        "listeners": 2,
        "scheduled_jobs": 3,
        "executions": 4,
        "log_records": 5,
        "blocking_events": 6,
        "api_writes": 7,
        "listener_misses": 8,
        "lifecycle_events": 9,
        "counter_slices": 10,
        "apps": 1,
    }

    seed_db._print_summary("healthy", output, summary)

    assert capsys.readouterr().out.splitlines() == [
        f"Seeded scenario 'healthy' -> {output}",
        "  apps:             1",
        "  listeners:        2",
        "  scheduled_jobs:   3",
        "  executions:       4",
        "  log_records:      5",
        "  blocking_events:  6",
        "  api_writes:       7",
        "  listener_misses:  8",
        "  lifecycle_events: 9",
        "  counter_slices:   10",
    ]


def _app_manifest_scenario(ctx: seed_scenarios.SeedContext) -> None:
    """Scenario that exercises ``add_app_manifest()`` in isolation, including its defaults."""
    ctx.add_app_manifest(
        app_key="manifest_test_app",
        class_name="ManifestTestApp",
        display_name="Manifest Test App",
        description="Exercises the seed helper",
        filename="manifest_test_app.py",
        enabled=False,
        autostart=False,
    )


def test_add_app_manifest_inserts_row_with_correct_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """``SeedContext.add_app_manifest()`` inserts a row with the exact fields passed in,
    storing booleans as 0/1 integers (SQLite convention -- see migrations_sql/011.sql).
    """
    monkeypatch.setitem(seed_db.SCENARIOS, "test_app_manifest", _app_manifest_scenario)

    output = tmp_path / "app_manifest.db"
    tmp = output.with_name(output.name + ".tmp")

    seed_db.generate_scenario("test_app_manifest", output, tmp)

    conn = sqlite3.connect(output)
    try:
        row = conn.execute(
            "SELECT app_key, class_name, display_name, description, filename, enabled, autostart "
            "FROM app_manifests WHERE app_key = ?",
            ("manifest_test_app",),
        ).fetchone()
    finally:
        conn.close()

    # positions match the SELECT column list above: ..., enabled=0, autostart=0
    assert row == (
        "manifest_test_app",
        "ManifestTestApp",
        "Manifest Test App",
        "Exercises the seed helper",
        "manifest_test_app.py",
        0,
        0,
    )


def _bad_fk_scenario(ctx: seed_scenarios.SeedContext) -> None:
    """Scenario that deliberately inserts an execution referencing a listener that doesn't exist."""
    session_id = ctx.add_session(started_at=0.0, last_heartbeat_at=1.0)
    ctx.add_execution(
        make_execution_record(
            execution_id="test_bad_fk_0001",
            session_id=session_id,
            listener_id=999_999,  # no listeners row has this id -- real FK constraint violation
            job_id=None,
        )
    )


def test_fk_violation_detected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A dangling `executions.listener_id` aborts the run with a foreign key violation.

    `executions.listener_id` is a real `REFERENCES listeners(id)` foreign key (unlike
    `log_records.execution_id`, see test_consistency_assertion_catches_dangling_execution_id
    below), so SQLite's own FK enforcement (`PRAGMA foreign_keys = ON`, set immediately after
    connect) raises `sqlite3.IntegrityError` at INSERT time -- no `INSERT OR REPLACE` or other
    silent-corruption workaround is used to make this pass; the violation is left to happen
    and the test verifies the script's own integrity machinery catches it.
    """
    monkeypatch.setitem(seed_db.SCENARIOS, "test_bad_fk", _bad_fk_scenario)

    output = tmp_path / "bad_fk.db"
    tmp = output.with_name(output.name + ".tmp")

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        seed_db.generate_scenario("test_bad_fk", output, tmp)

    assert not output.exists(), "output file must not be written when a scenario fails integrity checks"


def _bad_log_record_scenario(ctx: seed_scenarios.SeedContext) -> None:
    """Scenario that deliberately inserts a log_records row with a dangling execution_id."""
    ctx.add_log_record(
        seq=1,
        timestamp=0.0,
        level="INFO",
        logger_name="hassette.test",
        message="dangling execution_id",
        execution_id="test_dangling_exec_0001",  # no executions row has this execution_id
        author="app",
    )


def test_consistency_assertion_catches_dangling_execution_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A dangling `log_records.execution_id` aborts the run via the consistency assertion.

    `log_records.execution_id` and `blocking_events.execution_id` are bare strings with no FK
    constraint (write-ordering in production means the execution row may not exist yet when a
    log line is written) -- so SQLite's own FK check can't catch this. The post-seed LEFT JOIN
    assertion (`_assert_no_dangling_execution_ids`) is what has to catch it instead.
    """
    monkeypatch.setitem(seed_db.SCENARIOS, "test_bad_log", _bad_log_record_scenario)

    output = tmp_path / "bad_log.db"
    tmp = output.with_name(output.name + ".tmp")

    with pytest.raises(seed_scenarios.SeedIntegrityError, match="log_records"):
        seed_db.generate_scenario("test_bad_log", output, tmp)

    assert not output.exists(), "output file must not be written when a scenario fails integrity checks"


def test_main_reports_clean_message_for_migration_lock_contention(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A same-path collision surfaces as a RuntimeError wrapping a real sqlite3.OperationalError
    (the shape migration_runner.py actually produces, not a raw OperationalError) -- main()
    must recognize this via the exception's __cause__ and print a clear message instead of
    letting the raw traceback leak.
    """
    lock_error = sqlite3.OperationalError("attempt to write a readonly database")

    def _fake_generate_scenario(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("Migration 3 (003.sql) failed: attempt to write a readonly database") from lock_error

    monkeypatch.setattr(seed_db, "generate_scenario", _fake_generate_scenario)
    monkeypatch.setattr(sys, "argv", ["seed_db.py", "--scenario", "healthy", "--output", str(tmp_path / "out.db")])

    with pytest.raises(SystemExit, match=r"Another seed_db\.py run may be writing"):
        seed_db.main()


def test_main_reraises_unrelated_migration_runtime_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A RuntimeError not caused by lock contention (a real migration bug) must propagate with
    its own message, not get swallowed into the friendly concurrent-run message -- proves the
    __cause__ check is narrow, not a blanket RuntimeError catch.
    """

    def _fake_generate_scenario(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("Migration 3 (003.sql) failed: unexpected token in CREATE TABLE statement")

    monkeypatch.setattr(seed_db, "generate_scenario", _fake_generate_scenario)
    monkeypatch.setattr(sys, "argv", ["seed_db.py", "--scenario", "healthy", "--output", str(tmp_path / "out.db")])

    with pytest.raises(RuntimeError, match="unexpected token"):
        seed_db.main()


@pytest.mark.skip(reason="requires a running hassette instance pointed at the seeded DB -- see issue #1435")
def test_cli_queries_against_seeded_db():
    """`hassette status/app/listener/job/log` return meaningful output against a seeded DB.

    hassette's CLI commands query a *running* hassette web API, which itself requires a live
    connection to Home Assistant to start (see design/specs/017-seed-db/design.md,
    "Dependencies and Assumptions" -- HA-optional startup is tracked separately as issue
    #1435). A seeded DB is a standalone SQLite file with no process behind it, so there is no
    way to automate this check today without either a real HA instance or the HA-optional
    startup mode this feature explicitly treats as a non-goal (see design.md "Non-Goals").

    Manual verification steps:
        1. `uv run python scripts/seed_db.py --scenario healthy --output /tmp/hassette-healthy.db`
        2. Point a running hassette instance's `database.path` at the seeded DB file (or copy
           the file into the instance's configured data directory).
        3. Start hassette against a real (or demo-stack) Home Assistant instance.
        4. Run each of: `hassette status`, `hassette app`, `hassette listener --app
           weather_watcher`, `hassette job`, `hassette log --app weather_watcher`.
        5. Confirm every command exits 0 and prints non-empty table output reflecting the
           seeded data (5 apps, mixed listener/job counts, execution history).
    """


# Lint and type checking have no automated test here -- they are verified by `prek -a`
# (ruff + pyright) during pre-commit review, not by this test suite.


@pytest.mark.parametrize("scenario", ALL_SCENARIOS)
def test_seeded_instance_names_are_ones_a_config_accepts(scenario: str, tmp_path: Path):
    """Seeded rows stand in for a real config's instances, so a page served from them sees real name shapes."""
    output = tmp_path / "seed.db"
    result = _run_seed_script(scenario, output)
    assert result.returncode == 0, result.stderr

    conn = sqlite3.connect(output)
    try:
        names = {
            name
            for table in ("listeners", "scheduled_jobs", "log_records", "blocking_events")
            for (name,) in conn.execute(f"SELECT DISTINCT instance_name FROM {table}")
        }
    finally:
        conn.close()

    assert not {name for name in names - {None, "__hassette__"} if instance_name_reason(name)}
