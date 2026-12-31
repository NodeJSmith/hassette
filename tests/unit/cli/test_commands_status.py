"""Unit tests for hassette status, telemetry, and dashboard commands."""

import pytest
from hassette_wire import AppInstance, AppStatus, ConfigReloadError, NeedsRestart, ResourceStatus, UnreadFile

from hassette.cli.commands.status import (
    DASHBOARD_COLUMNS,
    cmd_dashboard,
    cmd_status,
    cmd_telemetry,
)
from tests.support.web_manifest_helpers import make_app_list_response, make_app_summary
from tests.support.web_response_helpers import (
    make_app_activity,
    make_app_grid_entry,
    make_app_grid_response,
    make_app_health,
    make_system_status_response,
    make_telemetry_status_response,
)
from tests.unit.cli.conftest import (
    APP_GRID_ENDPOINT,
    INVOCATIONS_SENTINEL,
    PARTIAL_DATA_WARNING,
    CLIClientFactory,
    CommandRunner,
    MockTransportBuilder,
    grid_body_with_null_parts,
    resolve_path,
)

runner = CommandRunner("hassette.cli.commands.status.make_client")


def app_list_with_flag() -> dict:
    """An /api/apps body with one flagged and one healthy instance."""
    flagged = AppInstance(
        app_key="stuck_app",
        instance_name="StuckApp[0]",
        class_name="StuckApp",
        status=ResourceStatus.FAILED,
        needs_restart=NeedsRestart(reason="1 task still pending", pending_tasks=["StuckApp.poll"], flagged_at=0.0),
    )
    healthy = AppInstance(app_key="ok_app", instance_name="OkApp[0]", class_name="OkApp", status=ResourceStatus.RUNNING)
    apps = [
        make_app_summary(app_key="stuck_app", status=AppStatus.FAILED, instances=[flagged]),
        make_app_summary(app_key="ok_app", instances=[healthy]),
    ]
    return make_app_list_response(apps).model_dump(mode="json")


# cmd_status


class TestCmdStatus:
    def test_calls_correct_endpoint(self, cli_client_factory: CLIClientFactory) -> None:
        """Status command fetches from GET /api/health."""
        status_data = make_system_status_response()
        client = cli_client_factory.build_with_routes([("GET", "/api/health", 200, status_data.model_dump())])
        spy = runner.spy(client, cmd_status)

        assert "/api/health" in spy.paths

    def test_human_mode_renders_panel(self, cli_client_factory: CLIClientFactory) -> None:
        """Status command produces a key-value panel in human mode."""
        status_data = make_system_status_response(status="ok", version="0.2.0", uptime_seconds=90.0)
        client = cli_client_factory.build_with_routes([("GET", "/api/health", 200, status_data.model_dump())])
        output = runner.stdout(client, cmd_status)
        assert "ok" in output
        assert "0.2.0" in output

    def test_json_mode_outputs_valid_json(self, cli_client_factory: CLIClientFactory) -> None:
        """Status --json outputs a complete JSON object on stdout."""
        status_data = make_system_status_response()
        client = cli_client_factory.build_with_routes([("GET", "/api/health", 200, status_data.model_dump())])

        parsed = runner.json_output(client, cmd_status)
        assert parsed["status"] == "ok"
        assert "websocket_connected" in parsed

    def test_uptime_formatted_in_panel(self, cli_client_factory: CLIClientFactory) -> None:
        """uptime_seconds renders as human-readable via CliFormat annotation."""
        status_data = make_system_status_response(uptime_seconds=3661.0)
        client = cli_client_factory.build_with_routes([("GET", "/api/health", 200, status_data.model_dump())])
        output = runner.stdout(client, cmd_status)
        assert "1h 1m 1s" in output

    def test_app_count_labeled_as_instance_count(self, cli_client_factory: CLIClientFactory) -> None:
        """app_count renders as an instance count so it can't be read as the configured-app total."""
        status_data = make_system_status_response(app_count=20)
        client = cli_client_factory.build_with_routes([("GET", "/api/health", 200, status_data.model_dump())])
        output = runner.stdout(client, cmd_status)
        assert "20 tracked instances" in output

    @pytest.mark.parametrize("json_mode", [False, True])
    def test_reports_a_rejected_config_reload(self, cli_client_factory: CLIClientFactory, json_mode: bool) -> None:
        """A standing rejection shows the mistake and its file, in the panel's place for humans and as data in JSON."""
        error = ConfigReloadError(
            message="The configuration is invalid: web_api.port: bad",
            rejected_at=0.0,
            file="/config/hassette.toml",
            file_saved_at=0.0,
        )
        status_data = make_system_status_response().model_copy(update={"config_reload_error": error})
        client = cli_client_factory.build_with_routes(
            [("GET", "/api/health", 200, status_data.model_dump(mode="json"))]
        )

        if json_mode:
            parsed = runner.json_output(client, cmd_status)
            assert parsed["config_reload_error"]["file"] == "/config/hassette.toml"
            return
        output = runner.stdout(client, cmd_status)
        assert "Config reload rejected" in output
        assert "web_api.port: bad" in output
        assert "/config/hassette.toml" in output

    def test_lists_edits_that_are_not_in_use(self, cli_client_factory: CLIClientFactory) -> None:
        """Files come with the command that loads them, and settings that wait for a restart by name."""
        files = [UnreadFile(file="/apps/motion.py", saved_at=0.0), UnreadFile(file="/apps/old.py")]
        update = {"unread_files": files, "settings_needing_restart": ["web_api.port"]}
        status_data = make_system_status_response().model_copy(update=update)
        client = cli_client_factory.build_with_routes(
            [("GET", "/api/health", 200, status_data.model_dump(mode="json"))]
        )

        output = runner.stdout(client, cmd_status)

        assert "hassette app reload --changed" in output
        assert "/apps/motion.py (saved " in output
        assert "/apps/old.py (deleted)" in output
        assert "Settings that need a Hassette restart: web_api.port" in output

    @pytest.mark.parametrize(("unread_files", "warns"), [(None, True), ([], False)])
    def test_says_when_edits_could_not_be_looked_for(
        self, cli_client_factory: CLIClientFactory, unread_files: list[UnreadFile] | None, warns: bool
    ) -> None:
        status_data = make_system_status_response().model_copy(update={"unread_files": unread_files})
        client = cli_client_factory.build_with_routes(
            [("GET", "/api/health", 200, status_data.model_dump(mode="json"))]
        )
        assert ("could not check for edits" in runner.stderr(client, cmd_status)) is warns

    def test_lists_instances_that_need_a_restart(self, cli_client_factory: CLIClientFactory) -> None:
        """A flagged instance appears below the panel with its reason and pending tasks; a healthy one doesn't."""
        status_data = make_system_status_response()
        client = cli_client_factory.build_with_routes(
            [("GET", "/api/health", 200, status_data.model_dump()), ("GET", "/api/apps", 200, app_list_with_flag())]
        )
        output = runner.stdout(client, cmd_status)
        assert "1 app instance(s) need a hassette restart" in output
        assert "StuckApp[0]" in output
        assert "1 task still pending" in output
        assert "StuckApp.poll" in output
        assert "OkApp[0]" not in output

    def test_no_restart_section_when_nothing_is_flagged(self, cli_client_factory: CLIClientFactory) -> None:
        status_data = make_system_status_response()
        apps = make_app_list_response([make_app_summary()]).model_dump(mode="json")
        client = cli_client_factory.build_with_routes(
            [("GET", "/api/health", 200, status_data.model_dump()), ("GET", "/api/apps", 200, apps)]
        )
        assert "need a hassette restart" not in runner.stdout(client, cmd_status)

    def test_unreadable_app_list_warns_instead_of_failing(self, cli_client_factory: CLIClientFactory) -> None:
        """/api/apps answers 503 while the database is down; status still renders and says the check was skipped."""
        status_data = make_system_status_response(version="0.2.0")
        client = cli_client_factory.build_with_routes(
            [("GET", "/api/health", 200, status_data.model_dump()), ("GET", "/api/apps", 503, {"detail": "down"})]
        )
        assert "0.2.0" in runner.stdout(client, cmd_status)
        assert "could not read the app list" in runner.stderr(client, cmd_status)

    def test_json_mode_stays_one_health_document(self, cli_client_factory: CLIClientFactory) -> None:
        """--json never makes the app-list request, so stdout is exactly the health document."""
        status_data = make_system_status_response()
        builder = MockTransportBuilder()
        builder.add("GET", "/api/health", 200, status_data.model_dump())
        builder.add("GET", "/api/apps", 200, app_list_with_flag())
        client = cli_client_factory.build(builder.build(), json_mode=True)

        parsed = runner.json_output(client, cmd_status)

        assert parsed["status"] == status_data.status
        assert builder.captured_paths == ["/api/health"]

    def test_status_degraded_prints_status_not_error(self, cli_client_factory: CLIClientFactory) -> None:
        """Status command prints status body (not an error) when instance is 'degraded' (200)."""
        status_data = make_system_status_response(status="degraded", websocket_connected=False)
        client = cli_client_factory.build_with_routes([("GET", "/api/health", 200, status_data.model_dump())])
        output = runner.stdout(client, cmd_status)
        assert "degraded" in output

    def test_status_starting_prints_status_not_error(self, cli_client_factory: CLIClientFactory) -> None:
        """Status command prints status body (not an error) when instance is 'starting' (200)."""
        status_data = make_system_status_response(status="starting", websocket_connected=False)
        client = cli_client_factory.build_with_routes([("GET", "/api/health", 200, status_data.model_dump())])
        output = runner.stdout(client, cmd_status)
        assert "starting" in output


# cmd_telemetry


class TestCmdTelemetry:
    def test_calls_correct_endpoint(self, cli_client_factory: CLIClientFactory) -> None:
        """Telemetry command fetches from GET /api/telemetry/status."""
        tel_data = make_telemetry_status_response()
        client = cli_client_factory.build_with_routes([("GET", "/api/telemetry/status", 200, tel_data.model_dump())])
        spy = runner.spy(client, cmd_telemetry)

        assert "/api/telemetry/status" in spy.paths

    def test_human_mode_renders_panel(self, cli_client_factory: CLIClientFactory) -> None:
        """Telemetry command produces a key-value panel showing degraded field."""
        tel_data = make_telemetry_status_response(degraded=False)
        client = cli_client_factory.build_with_routes([("GET", "/api/telemetry/status", 200, tel_data.model_dump())])
        output = runner.stdout(client, cmd_telemetry)
        assert "degraded" in output

    def test_json_mode_outputs_valid_json(self, cli_client_factory: CLIClientFactory) -> None:
        """Telemetry --json outputs a complete JSON object."""
        tel_data = make_telemetry_status_response(dropped_overflow=5)
        client = cli_client_factory.build_with_routes([("GET", "/api/telemetry/status", 200, tel_data.model_dump())])

        parsed = runner.json_output(client, cmd_telemetry)
        assert parsed["dropped_overflow"] == 5

    def test_503_renders_degraded_status_human_mode(self, cli_client_factory: CLIClientFactory) -> None:
        """A 503 (degraded DB) prints the status body, not an error, and does not exit."""
        tel_data = make_telemetry_status_response(degraded=True)
        client = cli_client_factory.build_with_routes([("GET", "/api/telemetry/status", 503, tel_data.model_dump())])
        output = runner.stdout(client, cmd_telemetry)
        assert "degraded" in output

    def test_503_outputs_status_json_mode_exit_zero(self, cli_client_factory: CLIClientFactory) -> None:
        """A 503 in json mode emits the deserialized status (no error doc) and exits 0."""
        tel_data = make_telemetry_status_response(degraded=True)
        client = cli_client_factory.build_with_routes([("GET", "/api/telemetry/status", 503, tel_data.model_dump())])

        parsed = runner.json_output(client, cmd_telemetry)
        assert parsed["degraded"] is True
        assert "error" not in parsed


# cmd_dashboard


class TestCmdDashboard:
    def test_calls_correct_endpoint(self, cli_client_factory: CLIClientFactory) -> None:
        """Dashboard command fetches from GET the app-grid endpoint."""
        grid = make_app_grid_response()
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, grid.model_dump())])
        spy = runner.spy(client, cmd_dashboard)

        assert any(APP_GRID_ENDPOINT in p for p in spy.paths)

    def test_human_mode_renders_table(self, cli_client_factory: CLIClientFactory) -> None:
        """Dashboard command renders a table with app rows."""
        grid = make_app_grid_response()
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, grid.model_dump())])
        output = runner.stdout(client, cmd_dashboard)
        # Table headers must always be visible
        assert "App" in output
        assert "Health" in output
        # app_key value appears (possibly truncated by Rich if terminal is narrow)
        assert "test_app" in output or "test_a" in output

    def test_json_mode_outputs_list(self, cli_client_factory: CLIClientFactory) -> None:
        """Dashboard --json outputs the apps list as JSON array."""
        grid = make_app_grid_response()
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, grid.model_dump())])

        parsed = runner.json_output(client, cmd_dashboard)
        assert isinstance(parsed, list)
        assert set(parsed[0]) == {"app", "activity"}
        assert parsed[0]["app"]["app_key"] == "test_app"

    def test_null_stats_renders_blank_cells_not_healthy(self, cli_client_factory: CLIClientFactory) -> None:
        """A row whose stats didn't compute shows blank count and health cells, never 0 or excellent."""
        client = cli_client_factory.build_with_routes(
            [("GET", APP_GRID_ENDPOINT, 200, grid_body_with_null_parts("stats", since=None))]
        )

        output = runner.stdout(client, cmd_dashboard)
        assert "excellent" not in output
        assert str(INVOCATIONS_SENTINEL) not in output

    def test_missing_stats_warns_on_stderr(self, cli_client_factory: CLIClientFactory) -> None:
        body = grid_body_with_null_parts("stats", "blocking_event_count", since=None)
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, body)])

        assert "stats, blocking_event_count" in runner.stderr(client, cmd_dashboard)

    def test_unrequested_windowed_parts_do_not_warn(self, cli_client_factory: CLIClientFactory) -> None:
        """The dashboard sends no since, so null buckets and last error are expected, not a failure."""
        body = grid_body_with_null_parts("activity_buckets", "last_error", since=None)
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, body)])

        assert PARTIAL_DATA_WARNING not in runner.stderr(client, cmd_dashboard)

    def test_dashboard_columns_defined(self) -> None:
        """DASHBOARD_COLUMNS includes the core per-app fields."""
        field_names = [c.field for c in DASHBOARD_COLUMNS]
        assert "app.app_key" in field_names
        assert "activity.stats.health.health_status" in field_names
        assert "activity.stats.health.handler_avg_duration_ms" in field_names
        assert "activity.stats.health.job_avg_duration_ms" in field_names
        assert "activity.stats.health.last_activity_ts" in field_names

    def test_dashboard_column_paths_resolve_on_a_populated_row(self) -> None:
        """No column is blank because its path is stale: each one reads a value from a full row."""
        row = make_app_grid_entry().model_dump(mode="json")
        assert {c.field for c in DASHBOARD_COLUMNS if resolve_path(row, c.field) is None} == set()

    def test_status_and_health_are_colored_on_a_terminal_and_plain_when_piped(
        self, cli_client_factory: CLIClientFactory
    ) -> None:
        entry = make_app_grid_entry(
            app=make_app_summary(app_key="my_app", status=AppStatus.FAILED),
            activity=make_app_activity(health=make_app_health(health_status="warning")),
        )
        body = make_app_grid_response([entry]).model_dump(mode="json")
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, body)])

        colored = runner.terminal_stdout(client, cmd_dashboard)
        assert "\x1b[31mfailed" in colored
        assert "\x1b[33mwarning" in colored
        assert "mmy_app" not in colored, "the app key must stay unstyled"

        plain = runner.stdout(client, cmd_dashboard)
        assert "failed" in plain
        assert "warning" in plain
        assert "\x1b[" not in plain

    def test_dashboard_columns_count_is_compact(self) -> None:
        """Dashboard uses at most 8 columns for readability in 80-col terminals."""
        assert len(DASHBOARD_COLUMNS) <= 8, f"Too many columns: {len(DASHBOARD_COLUMNS)}"
