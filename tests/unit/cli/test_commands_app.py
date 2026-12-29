"""Unit tests for hassette app, app health, app activity, app config, and app source commands."""

from typing import Any
from unittest.mock import patch

import pytest
from hassette_wire import AppInstance, AppStatus, ExecutionStatus, NeedsRestart, ResourceStatus

from hassette.cli.client import HassetteCLIClient
from hassette.cli.commands.app import (
    APP_ACTIVITY_COLUMNS,
    APP_INSTANCE_COLUMNS,
    APP_LIST_COLUMNS,
    cmd_app,
    cmd_app_activity,
    cmd_app_config,
    cmd_app_health,
    cmd_app_instances,
    cmd_app_source,
)
from hassette.cli.context import CLIContext
from hassette.cli.formatters import now_epoch
from hassette.const.misc import SECONDS_PER_HOUR
from tests.support.web_manifest_helpers import make_app_list_response, make_app_summary
from tests.support.web_response_helpers import (
    make_app_activity,
    make_app_config_response,
    make_app_grid_entry,
    make_app_grid_response,
    make_app_health,
    make_app_source,
)
from tests.support.web_telemetry_helpers import make_activity_feed_entry
from tests.unit.cli.conftest import (
    APP_GRID_ENDPOINT,
    APPS_ENDPOINT,
    INVOCATIONS_SENTINEL,
    NOW_EPOCH,
    PARTIAL_DATA_WARNING,
    SINCE_EPOCH,
    CLIClientFactory,
    CommandRunner,
    fixed_now,
    grid_body,
    grid_body_with_null_parts,
    resolve_path,
)

runner = CommandRunner("hassette.cli.commands.app.make_client")
ACTIVITY_ENDPOINT = "/api/telemetry/app/my-app/activity"
UNKNOWN_APP_PROBLEM = {"title": "Not Found", "status": 404, "detail": "App 'typo' not found", "code": "app_not_found"}

# cmd_app (bare — list all apps)


class TestCmdApp:
    def test_reads_grid_over_the_last_hour(self, cli_client_factory: CLIClientFactory) -> None:
        """Bare app command reads GET /api/telemetry/app-grid with since = now - 1h on the CLI's clock."""
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, grid_body())])
        with patch("hassette.cli.formatters.now_epoch", fixed_now):
            spy = runner.spy(client, cmd_app)

        assert spy.params_for("app-grid")["since"] == pytest.approx(NOW_EPOCH - SECONDS_PER_HOUR)

    def test_human_mode_renders_app_and_hour_invocations(self, cli_client_factory: CLIClientFactory) -> None:
        """The table shows app fields and activity.total_invocations under Invoc/1h."""
        entry = make_app_grid_entry(
            app=make_app_summary(app_key="my_app", status=AppStatus.RUNNING, display_name="My App"),
            activity=make_app_activity(total_invocations=INVOCATIONS_SENTINEL),
        )
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, grid_body([entry]))])
        output = runner.stdout(client, cmd_app)
        assert "my_app" in output
        assert "running" in output
        assert str(INVOCATIONS_SENTINEL) in output

    def test_restart_column_shows_count_only_when_flagged(self, cli_client_factory: CLIClientFactory) -> None:
        """The Restart column shows a flagged app's count and stays blank for an app with none."""
        flagged = make_app_summary(app_key="stuck_app", status=AppStatus.FAILED, needs_restart_count=7)
        entries = [make_app_grid_entry(app=flagged), make_app_grid_entry(app=make_app_summary(app_key="ok_app"))]
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, grid_body(entries))])
        output = runner.stdout(client, cmd_app)
        assert "Restart" in output
        [stuck_line] = [line for line in output.splitlines() if "stuck_app" in line]
        [ok_line] = [line for line in output.splitlines() if "ok_app" in line]
        assert " 7 " in stuck_line
        assert " 0 " not in ok_line

    def test_debug_column_marks_an_app_with_any_captured_instance(self, cli_client_factory: CLIClientFactory) -> None:
        """A forgotten capture shows in the default listing (spec 148 D4)."""
        instances = [
            AppInstance(
                app_key="loud_app",
                instance_name=name,
                class_name="LoudApp",
                status=ResourceStatus.RUNNING,
                debug_capture=name == "b",
            )
            for name in ("a", "b")
        ]
        loud = make_app_summary(app_key="loud_app", instances=instances)
        entries = [make_app_grid_entry(app=loud), make_app_grid_entry(app=make_app_summary(app_key="quiet_app"))]
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, grid_body(entries))])
        output = runner.stdout(client, cmd_app)
        assert "Debug" in output
        [loud_line] = [line for line in output.splitlines() if "loud_app" in line]
        [quiet_line] = [line for line in output.splitlines() if "quiet_app" in line]
        assert " on " in loud_line
        assert " on " not in quiet_line

    def test_json_mode_outputs_app_activity_rows(self, cli_client_factory: CLIClientFactory) -> None:
        """App --json outputs the grid rows as a JSON array of {app, activity}."""
        entry = make_app_grid_entry(app=make_app_summary(app_key="my_app"))
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, grid_body([entry]))])

        parsed = runner.json_output(client, cmd_app)
        assert isinstance(parsed, list)
        assert set(parsed[0]) == {"app", "activity"}
        assert parsed[0]["app"]["app_key"] == "my_app"

    def test_empty_result_shows_no_results(self, cli_client_factory: CLIClientFactory) -> None:
        """App renders a no-results message when the grid is empty."""
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, grid_body([]))])
        assert "No results" in runner.stderr(client, cmd_app)

    def test_null_stats_renders_a_blank_invocations_cell(self, cli_client_factory: CLIClientFactory) -> None:
        """A row whose stats didn't compute shows a blank Invoc/1h cell, never a count."""
        client = cli_client_factory.build_with_routes(
            [("GET", APP_GRID_ENDPOINT, 200, grid_body_with_null_parts("stats"))]
        )
        output = runner.stdout(client, cmd_app)
        assert "test_app" in output
        assert str(INVOCATIONS_SENTINEL) not in output
        assert " 0 " not in output

    def test_missing_parts_warn_on_stderr_by_field_name(self, cli_client_factory: CLIClientFactory) -> None:
        """Every null part is named, windowed ones included, since the command sends a since."""
        body = grid_body_with_null_parts("stats", "last_error", "blocking_event_count")
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, body)])

        # Two runs on purpose: the runner captures one stream per invocation.
        assert "stats, last_error, blocking_event_count" in runner.stderr(client, cmd_app)
        assert "last_error" not in runner.stdout(client, cmd_app)

    def test_a_part_an_older_server_never_sent_is_not_reported_as_failed(
        self, cli_client_factory: CLIClientFactory
    ) -> None:
        body = grid_body_with_null_parts("refused_calls")
        for part in ("newest_run", "last_action"):
            del body["apps"][0]["activity"][part]
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, body)])

        warning = runner.stderr(client, cmd_app)

        assert "refused_calls" in warning
        assert "newest_run" not in warning
        assert "last_action" not in warning

    def test_missing_parts_warn_in_json_mode_without_touching_stdout(
        self, cli_client_factory: CLIClientFactory
    ) -> None:
        client = cli_client_factory.build_with_routes(
            [("GET", APP_GRID_ENDPOINT, 200, grid_body_with_null_parts("activity_buckets"))]
        )
        assert "activity_buckets" in runner.stderr(client, cmd_app, ctx=CLIContext(json_mode=True))
        assert runner.json_output(client, cmd_app)[0]["activity"]["activity_buckets"] is None

    def test_windowed_parts_warn_only_when_the_since_echo_says_a_window_was_requested(
        self, cli_client_factory: CLIClientFactory
    ) -> None:
        """An all-time echo (since=None) means buckets and last error never ran, so their nulls aren't failures."""
        activity = make_app_activity().model_copy(update={"activity_buckets": None, "last_error": None})
        body = make_app_grid_response([make_app_grid_entry(activity=activity)], since=None).model_dump(mode="json")
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, body)])
        assert PARTIAL_DATA_WARNING not in runner.stderr(client, cmd_app)

    def test_fully_successful_grid_prints_no_warning(self, cli_client_factory: CLIClientFactory) -> None:
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, grid_body())])
        assert PARTIAL_DATA_WARNING not in runner.stderr(client, cmd_app)

    def test_empty_grid_prints_no_warning(self, cli_client_factory: CLIClientFactory) -> None:
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, grid_body([]))])
        assert PARTIAL_DATA_WARNING not in runner.stderr(client, cmd_app)

    def test_app_list_columns_defined(self) -> None:
        """APP_LIST_COLUMNS reads app fields from `app` and the hour's invocations from `activity`."""
        field_names = [c.field for c in APP_LIST_COLUMNS]
        assert "app.app_key" in field_names
        assert "app.status" in field_names
        assert "app.display_name" in field_names
        assert "app.instance_count" in field_names
        assert "app.autostart" in field_names
        assert "activity.stats.total_invocations" in field_names

    def test_app_list_column_paths_resolve_on_a_populated_row(self) -> None:
        """No column is blank because its path is stale: each one reads a value from a full row."""
        row = make_app_grid_entry().model_dump(mode="json")
        assert {c.field for c in APP_LIST_COLUMNS if resolve_path(row, c.field) is None} == set()

    def test_app_list_columns_count_is_compact(self) -> None:
        """APP_LIST_COLUMNS uses at most 10 columns for readability."""
        assert len(APP_LIST_COLUMNS) <= 10

    def test_status_is_colored_on_a_terminal_and_plain_when_piped(self, cli_client_factory: CLIClientFactory) -> None:
        entry = make_app_grid_entry(app=make_app_summary(app_key="my_app", status=AppStatus.FAILED))
        body = make_app_grid_response([entry]).model_dump(mode="json")
        client = cli_client_factory.build_with_routes([("GET", APP_GRID_ENDPOINT, 200, body)])

        colored = runner.terminal_stdout(client, cmd_app)
        assert "\x1b[31mfailed" in colored
        assert "mmy_app" not in colored, "the app key must stay unstyled"

        plain = runner.stdout(client, cmd_app)
        assert "failed" in plain
        assert "\x1b[" not in plain


# cmd_app_instances


class TestCmdAppInstances:
    @pytest.fixture
    def summary_body(self) -> dict[str, Any]:
        """my-app with a running instance, a failed one flagged needs-restart, and one outside the config."""
        instances = [
            AppInstance(app_key="my-app", instance_name="office", class_name="MyApp", status=ResourceStatus.RUNNING),
            AppInstance(
                app_key="my-app",
                instance_name="garage",
                class_name="MyApp",
                status=ResourceStatus.FAILED,
                error_message="boom in garage",
                needs_restart=NeedsRestart(reason="1 task still pending", flagged_at=0.0),
            ),
            AppInstance(
                app_key="my-app",
                instance_name="attic",
                class_name="MyApp",
                status=ResourceStatus.RUNNING,
                in_current_config=False,
            ),
        ]
        return make_app_summary(app_key="my-app", instance_count=3, instances=instances).model_dump(mode="json")

    def test_reads_the_app_summary_endpoint(
        self, cli_client_factory: CLIClientFactory, summary_body: dict[str, Any]
    ) -> None:
        client = cli_client_factory.build_with_routes([("GET", "/api/apps/my-app", 200, summary_body)])
        spy = runner.spy(client, cmd_app_instances, "my-app")

        assert any(p.endswith("/api/apps/my-app") for p in spy.paths)

    def test_human_mode_renders_one_row_per_instance(
        self, cli_client_factory: CLIClientFactory, summary_body: dict[str, Any]
    ) -> None:
        client = cli_client_factory.build_with_routes([("GET", "/api/apps/my-app", 200, summary_body)])
        lines = runner.stdout(client, cmd_app_instances, "my-app").splitlines()

        garage = next(line for line in lines if "garage" in line)
        attic = next(line for line in lines if "attic" in line)
        office = next(line for line in lines if "office" in line)
        assert all(text in garage for text in ("failed", "boom in garage", "yes"))
        assert "False" in attic
        assert "True" in office
        assert "yes" not in office

    def test_json_mode_prints_the_app_summary_unchanged(
        self, cli_client_factory: CLIClientFactory, summary_body: dict[str, Any]
    ) -> None:
        client = cli_client_factory.build_with_routes([("GET", "/api/apps/my-app", 200, summary_body)], json_mode=True)

        assert runner.json_output(client, cmd_app_instances, "my-app") == summary_body

    def test_unknown_app_exits_nonzero_with_the_server_detail(self, cli_client_factory: CLIClientFactory) -> None:
        client = cli_client_factory.build_with_routes([("GET", "/api/apps/typo", 404, UNKNOWN_APP_PROBLEM)])

        code, stderr = runner.usage_error(client, cmd_app_instances, "typo")

        assert code == 1
        assert "App 'typo' not found" in stderr

    def test_instance_column_paths_name_instance_fields(self, summary_body: dict[str, Any]) -> None:
        """No column is blank because its path is stale: each one names a key of the dumped instance."""
        instance = summary_body["instances"][0]
        assert {c.field for c in APP_INSTANCE_COLUMNS} <= instance.keys()


# cmd_app_health


class TestCmdAppHealth:
    def test_unknown_app_exits_nonzero_with_the_server_detail(self, cli_client_factory: CLIClientFactory) -> None:
        client = cli_client_factory.build_with_routes(
            [("GET", "/api/telemetry/app/typo/health", 404, UNKNOWN_APP_PROBLEM)]
        )

        code, stderr = runner.usage_error(client, cmd_app_health, "typo")

        assert code == 1
        assert "App 'typo' not found" in stderr

    def test_unknown_app_in_json_mode_prints_an_error_document(self, cli_client_factory: CLIClientFactory) -> None:
        client = cli_client_factory.build_with_routes(
            [("GET", "/api/telemetry/app/typo/health", 404, UNKNOWN_APP_PROBLEM)], json_mode=True
        )

        parsed = runner.json_error(client, cmd_app_health, "typo")

        assert (parsed["error"], parsed["status"]) == (True, 404)
        assert "App 'typo' not found" in parsed["detail"]

    def test_calls_correct_endpoint(self, cli_client_factory: CLIClientFactory) -> None:
        """App health fetches from GET /api/telemetry/app/{key}/health."""
        health = make_app_health()
        client = cli_client_factory.build_with_routes(
            [("GET", "/api/telemetry/app/my-app/health", 200, health.model_dump())]
        )
        spy = runner.spy(client, cmd_app_health, "my-app")

        assert any("/api/telemetry/app/my-app/health" in p for p in spy.paths)

    def test_instance_name_passed_as_query_param(self, cli_client_factory: CLIClientFactory) -> None:
        """App health --instance office checks the name and sends it."""
        health = make_app_health()
        instance_resp = AppInstance(
            app_key="my-app", instance_name="office", class_name="MyApp", status=ResourceStatus.RUNNING
        )
        app_summary = make_app_summary(app_key="my-app", instances=[instance_resp])
        app_list = make_app_list_response([app_summary])
        client = cli_client_factory.build_with_routes(
            [
                ("GET", APPS_ENDPOINT, 200, app_list.model_dump()),
                ("GET", "/api/telemetry/app/my-app/health", 200, health.model_dump()),
            ]
        )
        spy = runner.spy(client, cmd_app_health, "my-app", instance="office")

        assert spy.params_for("health")["instance_name"] == "office"

    def test_human_mode_renders_panel(self, cli_client_factory: CLIClientFactory) -> None:
        """App health renders a key-value detail panel."""
        health = make_app_health(health_status="excellent", error_rate=0.05)
        client = cli_client_factory.build_with_routes(
            [("GET", "/api/telemetry/app/my-app/health", 200, health.model_dump())]
        )
        output = runner.stdout(client, cmd_app_health, "my-app")
        assert "health_status" in output
        assert "excellent" in output

    def test_json_mode_outputs_valid_json(self, cli_client_factory: CLIClientFactory) -> None:
        """App health --json outputs a JSON object."""
        health = make_app_health(error_rate=0.1)
        client = cli_client_factory.build_with_routes(
            [("GET", "/api/telemetry/app/my-app/health", 200, health.model_dump())]
        )

        parsed = runner.json_output(client, cmd_app_health, "my-app")
        assert parsed["error_rate"] == pytest.approx(0.1)
        assert "health_status" in parsed


# cmd_app_activity


class TestCmdAppActivity:
    @pytest.fixture
    def activity_client(self, cli_client_factory: CLIClientFactory) -> HassetteCLIClient:
        """A client serving one default activity entry from my-app's activity feed."""
        entry = make_activity_feed_entry()
        return cli_client_factory.build_with_routes([("GET", ACTIVITY_ENDPOINT, 200, [entry.model_dump()])])

    def test_calls_correct_endpoint(self, activity_client: HassetteCLIClient) -> None:
        """App activity fetches from GET /api/telemetry/app/{key}/activity."""
        spy = runner.spy(activity_client, cmd_app_activity, "my-app")

        assert any(ACTIVITY_ENDPOINT in p for p in spy.paths)

    def test_no_instance_omits_instance_name(self, activity_client: HassetteCLIClient) -> None:
        """App activity with no --instance does NOT pass instance_name param."""
        spy = runner.spy(activity_client, cmd_app_activity, "my-app")

        # Not spy.params_for() — that asserts params were sent at all, and "no params" is one
        # of the passing outcomes here: the API returns all instances when instance_name is absent.
        activity_call = next(r for r in spy.calls if "activity" in r["path"])
        assert "instance_name" not in (activity_call["params"] or {})

    def test_since_and_limit_passed_as_params(self, activity_client: HassetteCLIClient) -> None:
        """App activity --since and --limit are forwarded as query params."""
        since_epoch = SINCE_EPOCH
        spy = runner.spy(activity_client, cmd_app_activity, "my-app", since=since_epoch, limit=10)

        params = spy.params_for("activity")
        assert params["since"] == since_epoch
        assert params["limit"] == 10

    def test_instance_passes_name_param(self, activity_client: HassetteCLIClient) -> None:
        """App activity --instance office passes instance_name=office."""
        spy = runner.spy(activity_client, cmd_app_activity, "my-app", instance="office")

        assert spy.params_for("activity")["instance_name"] == "office"

    def test_human_mode_renders_table(self, cli_client_factory: CLIClientFactory) -> None:
        """App activity renders a table with handler name and status."""
        # timestamp is pinned to "now" (not the shared fixed-epoch default) so the "When"
        # column always renders as "just now" — a fixed-epoch default grows by one digit
        # every ~10x days elapsed, stealing column width from Handler and truncating it
        # further than this test expects.
        entry = make_activity_feed_entry(handler_name="on_light_change", app_key="my-app", timestamp=now_epoch())
        client = cli_client_factory.build_with_routes([("GET", ACTIVITY_ENDPOINT, 200, [entry.model_dump()])])
        output = runner.stdout(client, cmd_app_activity, "my-app")
        # Rich may truncate the handler name in a narrow console — match the prefix
        assert "on_light_c" in output

    def test_status_is_colored_on_a_terminal_and_plain_when_piped(self, cli_client_factory: CLIClientFactory) -> None:
        entry = make_activity_feed_entry(status=ExecutionStatus.ERROR, handler_name="on_light_change")
        client = cli_client_factory.build_with_routes([("GET", ACTIVITY_ENDPOINT, 200, [entry.model_dump()])])

        colored = runner.terminal_stdout(client, cmd_app_activity, "my-app")
        assert "\x1b[31merror" in colored
        assert "mon_light" not in colored, "the handler name must stay unstyled"

        plain = runner.stdout(client, cmd_app_activity, "my-app")
        assert "error" in plain
        assert "\x1b[" not in plain

    def test_json_mode_outputs_list(self, cli_client_factory: CLIClientFactory) -> None:
        """App activity --json outputs entries as a JSON array."""
        entry = make_activity_feed_entry(row_id="h-42")
        client = cli_client_factory.build_with_routes([("GET", ACTIVITY_ENDPOINT, 200, [entry.model_dump()])])

        parsed = runner.json_output(client, cmd_app_activity, "my-app")
        assert isinstance(parsed, list)
        assert parsed[0]["row_id"] == "h-42"

    def test_activity_columns_defined(self) -> None:
        """APP_ACTIVITY_COLUMNS includes key activity fields."""
        field_names = [c.field for c in APP_ACTIVITY_COLUMNS]
        assert "handler_name" in field_names
        assert "status" in field_names
        assert "kind" in field_names
        assert "timestamp" in field_names

    def test_activity_columns_count_is_compact(self) -> None:
        """APP_ACTIVITY_COLUMNS uses at most 8 columns for readability."""
        assert len(APP_ACTIVITY_COLUMNS) <= 8


# cmd_app_config


class TestCmdAppConfig:
    def test_calls_correct_endpoint(self, cli_client_factory: CLIClientFactory) -> None:
        """App config fetches from GET /api/apps/{key}/config."""
        cfg = make_app_config_response(app_key="my-app")
        client = cli_client_factory.build_with_routes([("GET", "/api/apps/my-app/config", 200, cfg.model_dump())])
        spy = runner.spy(client, cmd_app_config, "my-app")

        assert any("/api/apps/my-app/config" in p for p in spy.paths)

    def test_human_mode_renders_panel(self, cli_client_factory: CLIClientFactory) -> None:
        """App config renders a detail panel with app_key and class_name."""
        cfg = make_app_config_response(app_key="my-app", class_name="MyApp")
        client = cli_client_factory.build_with_routes([("GET", "/api/apps/my-app/config", 200, cfg.model_dump())])
        output = runner.stdout(client, cmd_app_config, "my-app")
        assert "my-app" in output
        assert "MyApp" in output

    def test_json_mode_outputs_valid_json(self, cli_client_factory: CLIClientFactory) -> None:
        """App config --json outputs a JSON object."""
        cfg = make_app_config_response(app_key="my-app", enabled=True)
        client = cli_client_factory.build_with_routes([("GET", "/api/apps/my-app/config", 200, cfg.model_dump())])

        parsed = runner.json_output(client, cmd_app_config, "my-app")
        assert parsed["app_key"] == "my-app"
        assert parsed["enabled"] is True

    def test_renders_config_values_not_schema_blob(self, cli_client_factory: CLIClientFactory) -> None:
        """App config shows masked config values but never dumps the inlined config_schema."""
        cfg = make_app_config_response(
            app_key="my-app",
            app_config={"setting_name": "visible_value"},
            config_schema={"properties": {"setting_name": {"SCHEMA_BLOB_MARKER": True}}},
        )
        client = cli_client_factory.build_with_routes([("GET", "/api/apps/my-app/config", 200, cfg.model_dump())])
        output = runner.stdout(client, cmd_app_config, "my-app")
        assert "visible_value" in output
        assert "SCHEMA_BLOB_MARKER" not in output

    @pytest.mark.parametrize(
        "app_config",
        [
            pytest.param({"setting_name": "visible_value"}, id="single-instance-dict"),
            pytest.param([{"setting_name": "first"}, {"setting_name": "second"}], id="multi-instance-list"),
            pytest.param([], id="empty-multi-instance-list"),
        ],
    )
    def test_json_mode_emits_app_config_verbatim_without_schema_blob(
        self, cli_client_factory: CLIClientFactory, app_config: dict[str, Any] | list[dict[str, Any]]
    ) -> None:
        """App config --json round-trips app_config as-is and never dumps the config_schema envelope.

        The empty-list case is the interesting one: it must stay ``[]`` rather than falling back
        to the default dict when a multi-instance app has no instances.
        """
        cfg = make_app_config_response(
            app_key="my-app",
            app_config=app_config,
            config_schema={"properties": {"setting_name": {"SCHEMA_BLOB_MARKER": True}}},
        )
        client = cli_client_factory.build_with_routes([("GET", "/api/apps/my-app/config", 200, cfg.model_dump())])
        parsed = runner.json_output(client, cmd_app_config, "my-app")
        assert parsed["app_config"] == app_config
        assert "config_schema" not in parsed


# cmd_app_source


class TestCmdAppSource:
    def test_calls_correct_endpoint(self, cli_client_factory: CLIClientFactory) -> None:
        """App source fetches from GET /api/apps/{key}/source."""
        src = make_app_source(app_key="my-app")
        client = cli_client_factory.build_with_routes([("GET", "/api/apps/my-app/source", 200, src.model_dump())])
        spy = runner.spy(client, cmd_app_source, "my-app")

        assert any("/api/apps/my-app/source" in p for p in spy.paths)

    def test_human_mode_renders_panel(self, cli_client_factory: CLIClientFactory) -> None:
        """App source renders a detail panel showing filename and content."""
        src = make_app_source(app_key="my-app", filename="my_app.py", content="class MyApp: pass\n")
        client = cli_client_factory.build_with_routes([("GET", "/api/apps/my-app/source", 200, src.model_dump())])
        output = runner.stdout(client, cmd_app_source, "my-app")
        assert "my_app.py" in output

    def test_json_mode_outputs_valid_json(self, cli_client_factory: CLIClientFactory) -> None:
        """App source --json outputs a JSON object with content field."""
        src = make_app_source(app_key="my-app", content="class MyApp: pass\n", line_count=1)
        client = cli_client_factory.build_with_routes([("GET", "/api/apps/my-app/source", 200, src.model_dump())])

        parsed = runner.json_output(client, cmd_app_source, "my-app")
        assert parsed["app_key"] == "my-app"
        assert "content" in parsed
        assert parsed["line_count"] == 1
