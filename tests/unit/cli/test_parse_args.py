"""Tests that dispatch through cyclopts' real ``parse_args`` — not direct function calls.

These tests exist because a bug (``--since 7d`` failing) went undetected: every existing
test called command functions directly with pre-converted values, so nothing exercised
cyclopts' flag parsing, type conversion, and subcommand routing end to end. ``app.parse_args``
performs the full pipeline and returns the resolved command function plus bound arguments
without executing the command.
"""

import re
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest
from rich.console import Console
from whenever import Instant

from hassette.cli import app
from hassette.const.misc import SECONDS_PER_DAY, SECONDS_PER_HOUR, SECONDS_PER_MINUTE
from hassette.server import EX_CONFIG
from tests.unit.cli.conftest import NOW_EPOCH, fixed_now

DOCKER_START_SCRIPT = Path(__file__).parents[3] / "scripts" / "docker_start.sh"


class TestSubcommandRouting:
    @pytest.mark.parametrize(
        ("argv", "expected_name"),
        [
            pytest.param(["app"], "cmd_app", id="app"),
            pytest.param(["app", "list"], "cmd_app", id="app-list"),
            pytest.param(["app", "health", "test-app"], "cmd_app_health", id="app-health"),
            pytest.param(["app", "activity", "test-app"], "cmd_app_activity", id="app-activity"),
            pytest.param(["app", "config", "test-app"], "cmd_app_config", id="app-config"),
            pytest.param(["app", "source", "test-app"], "cmd_app_source", id="app-source"),
            pytest.param(["app", "start", "test-app"], "cmd_app_start", id="app-start"),
            pytest.param(["app", "stop", "test-app"], "cmd_app_stop", id="app-stop"),
            pytest.param(["app", "reload", "test-app"], "cmd_app_reload", id="app-reload"),
            pytest.param(["config"], "cmd_config", id="config"),
            pytest.param(["dashboard"], "cmd_dashboard", id="dashboard"),
            pytest.param(["execution", "some-uuid"], "cmd_execution", id="execution"),
            pytest.param(["job"], "cmd_job", id="job"),
            pytest.param(["job", "42"], "cmd_job", id="job-id"),
            pytest.param(["job", "trigger", "42"], "cmd_job_trigger", id="job-trigger"),
            pytest.param(["listener"], "cmd_listener", id="listener"),
            pytest.param(["blocking"], "cmd_blocking", id="blocking"),
            pytest.param(["log"], "cmd_log", id="log"),
            pytest.param(["run"], "cmd_run", id="run"),
            pytest.param(["status"], "cmd_status", id="status"),
            pytest.param(["telemetry"], "cmd_telemetry", id="telemetry"),
        ],
    )
    def test_routes_to_expected_function(self, argv: list[str], expected_name: str) -> None:
        cmd, _bound, _ = app.parse_args(argv)
        assert cmd.__name__ == expected_name


class TestSinceConverterWiring:
    @pytest.mark.parametrize(
        ("argv", "expected_seconds_ago"),
        [
            pytest.param(["log", "--since", "7d"], 7 * SECONDS_PER_DAY, id="log-7d"),
            pytest.param(["blocking", "--since", "7d"], 7 * SECONDS_PER_DAY, id="blocking-7d"),
            pytest.param(["listener", "--since", "1h"], SECONDS_PER_HOUR, id="listener-1h"),
            pytest.param(["job", "--since", "30m"], 30 * SECONDS_PER_MINUTE, id="job-30m"),
            pytest.param(["app", "health", "test-app", "--since", "2w"], 14 * SECONDS_PER_DAY, id="app-health-2w"),
            pytest.param(["app", "activity", "test-app", "--since", "7d"], 7 * SECONDS_PER_DAY, id="app-activity-7d"),
        ],
    )
    def test_relative_since_through_dispatch(self, argv: list[str], expected_seconds_ago: int) -> None:
        with patch("hassette.cli.types.now_epoch", fixed_now):
            _cmd, bound, _ = app.parse_args(argv)

        since = bound.arguments["since"]
        assert isinstance(since, float)
        assert since == pytest.approx(NOW_EPOCH - expected_seconds_ago, abs=1)

    def test_absolute_since_through_dispatch(self) -> None:
        _cmd, bound, _ = app.parse_args(["log", "--since", "2026-05-22T18:00:00Z"])

        since = bound.arguments["since"]
        assert since == pytest.approx(Instant.parse_iso("2026-05-22T18:00:00Z").timestamp(), abs=1)

    def test_omitted_since_is_none(self) -> None:
        _cmd, bound, _ = app.parse_args(["log"])

        assert bound.arguments.get("since") is None


class TestFlagCombinations:
    def test_listener_app_since_limit(self) -> None:
        with patch("hassette.cli.types.now_epoch", fixed_now):
            _cmd, bound, _ = app.parse_args(["listener", "--app", "my-app", "--since", "1h", "--limit", "50"])

        assert bound.arguments["app"] == "my-app"
        assert bound.arguments["since"] == pytest.approx(NOW_EPOCH - SECONDS_PER_HOUR, abs=1)
        assert bound.arguments["limit"] == 50

    def test_blocking_app_instance(self) -> None:
        _cmd, bound, _ = app.parse_args(["blocking", "--app", "car_climate", "--instance", "1"])

        assert bound.arguments["app"] == "car_climate"
        assert bound.arguments["instance"] == "1"

    def test_job_trigger_binds_job_id(self) -> None:
        cmd, bound, _ = app.parse_args(["job", "trigger", "42"])

        assert cmd.__name__ == "cmd_job_trigger"
        assert bound.arguments["job_id"] == 42

    def test_job_id_still_routes_to_job_history(self) -> None:
        cmd, bound, _ = app.parse_args(["job", "42"])

        assert cmd.__name__ == "cmd_job"
        assert bound.arguments["job_id"] == 42

    def test_job_app_source_tier(self) -> None:
        _cmd, bound, _ = app.parse_args(["job", "--app", "my-app", "--source-tier", "framework"])

        assert bound.arguments["app"] == "my-app"
        assert bound.arguments["source_tier"] == "framework"

    def test_app_health_instance_since(self) -> None:
        with patch("hassette.cli.types.now_epoch", fixed_now):
            _cmd, bound, _ = app.parse_args(["app", "health", "test-app", "--instance", "office", "--since", "7d"])

        assert bound.arguments["instance"] == "office"
        assert bound.arguments["since"] == pytest.approx(NOW_EPOCH - 7 * SECONDS_PER_DAY, abs=1)

    def test_app_stop_instance_and_yes(self) -> None:
        cmd, bound, _ = app.parse_args(["app", "stop", "test-app", "--instance", "1", "--yes"])

        assert cmd.__name__ == "cmd_app_stop"
        assert bound.arguments["instance"] == "1"
        assert bound.arguments["yes"] is True

    def test_app_reload_instance_and_yes(self) -> None:
        cmd, bound, _ = app.parse_args(["app", "reload", "test-app", "--instance", "1", "--yes"])

        assert cmd.__name__ == "cmd_app_reload"
        assert bound.arguments["instance"] == "1"
        assert bound.arguments["yes"] is True

    def test_app_reload_all(self) -> None:
        cmd, bound, _ = app.parse_args(["app", "reload", "--all", "--yes"])

        assert cmd.__name__ == "cmd_app_reload"
        assert bound.arguments == {"all_apps": True, "yes": True}

    def test_app_debug_state_and_instance(self) -> None:
        cmd, bound, _ = app.parse_args(["app", "debug", "test-app", "on", "--instance", "1"])

        assert cmd.__name__ == "cmd_app_debug"
        assert bound.arguments["state"] == "on"
        assert bound.arguments["instance"] == "1"

    def test_execution_id_limit(self) -> None:
        _cmd, bound, _ = app.parse_args(["execution", "abc-123-def", "--limit", "100"])

        assert bound.arguments["execution_id"] == "abc-123-def"
        assert bound.arguments["limit"] == 100

    @pytest.mark.parametrize("command", [["log"], ["execution", "abc-123-def"]])
    def test_author(self, command: list[str]) -> None:
        _cmd, bound, _ = app.parse_args([*command, "--author", "all"])

        assert bound.arguments["author"] == "all"

    @pytest.mark.parametrize(
        ("argv", "expected"),
        [
            pytest.param(["run", "--app", "kitchen"], ["kitchen"], id="single"),
            pytest.param(["run", "-a", "kitchen"], ["kitchen"], id="short-flag"),
            pytest.param(["run", "--app", "kitchen", "--app", "porch"], ["kitchen", "porch"], id="repeated"),
            pytest.param(["run", "--app", "kitchen,porch"], ["kitchen,porch"], id="comma-separated"),
        ],
    )
    def test_run_app_flag(self, argv: list[str], expected: list[str]) -> None:
        _cmd, bound, _ = app.parse_args(argv)

        assert bound.arguments["app"] == expected

    @pytest.mark.parametrize(
        "argv",
        [
            pytest.param(["run", "--ha-url", "http://ha:8123"], id="long-flag"),
            pytest.param(["run", "-u", "http://ha:8123"], id="short-flag"),
        ],
    )
    def test_run_ha_url_flag(self, argv: list[str]) -> None:
        _cmd, bound, _ = app.parse_args(argv)

        assert bound.arguments["base_url"] == "http://ha:8123"


class TestInvalidInputRejection:
    @pytest.mark.parametrize(
        "argv",
        [
            pytest.param(["log", "--since", "banana"], id="invalid-since"),
            pytest.param(["log", "--author", "bogus"], id="invalid-author"),
            pytest.param(["app", "debug", "test-app", "maybe"], id="invalid-debug-state"),
            pytest.param(["log", "--source-tier", "app"], id="log-rejects-source-tier"),
            pytest.param(["execution"], id="missing-required-arg"),
            pytest.param(["run", "--base-url", "http://ha:8123"], id="rejects-base-url"),
            pytest.param(["run", "--url", "http://ha:8123"], id="rejects-url"),
        ],
    )
    def test_raises_system_exit(self, argv: list[str]) -> None:
        with pytest.raises(SystemExit):
            app.parse_args(argv)


class TestGlobalFlagWiring:
    def test_json_flag(self) -> None:
        cmd, bound, _ = app.meta.parse_args(["--json", "log"])

        assert cmd.__name__ == "launcher"
        assert bound.arguments["json"] is True
        assert "log" in bound.arguments["tokens"]

    def test_debug_flag(self) -> None:
        _cmd, bound, _ = app.meta.parse_args(["--debug", "status"])

        assert bound.arguments["debug"] is True

    def test_config_file_flag(self) -> None:
        _cmd, bound, _ = app.meta.parse_args(["--config-file", "/some/path.toml", "status"])

        assert bound.arguments["config_file"] == Path("/some/path.toml")

    def test_config_dir_flag_after_the_run_token(self) -> None:
        """docker_start.sh passes container args after `run`; global flags there must still bind."""
        _cmd, bound, _ = app.meta.parse_args(["run", "--check", "--config-dir", "/cfg"])

        assert bound.arguments["config_dir"] == Path("/cfg")
        assert list(bound.arguments["tokens"]) == ["run", "--check"]

    def test_docker_passthrough_flags_match_the_cli(self) -> None:
        """docker_start.sh skips the check for these args; each must make `hassette run` print and exit."""
        match = re.search(r"^PASSTHROUGH_FLAGS=\((.*)\)$", DOCKER_START_SCRIPT.read_text(), re.MULTILINE)
        assert match is not None

        assert set(match.group(1).split()) == {*app.help_flags, *app.version_flags}

    def test_docker_ex_config_matches_the_cli(self) -> None:
        """docker_start.sh halts with the config remedy on this exit code."""
        match = re.search(r"^EX_CONFIG=(\d+)", DOCKER_START_SCRIPT.read_text(), re.MULTILINE)
        assert match is not None

        assert int(match.group(1)) == EX_CONFIG

    def test_run_check_flag(self) -> None:
        cmd, bound, _ = app.parse_args(["run", "--check"])

        assert cmd.__name__ == "cmd_run"
        assert bound.arguments["check"] is True

    def test_no_global_flags(self) -> None:
        _cmd, bound, _ = app.meta.parse_args(["log"])

        assert not bound.arguments.get("json", False)
        assert not bound.arguments.get("debug", False)

    def test_server_url_flag(self) -> None:
        _cmd, bound, _ = app.meta.parse_args(["--server-url", "https://example.com/hassette", "status"])

        assert bound.arguments["server_url"] == "https://example.com/hassette"

    def test_server_url_short_flag(self) -> None:
        _cmd, bound, _ = app.meta.parse_args(["-s", "https://example.com/hassette", "status"])

        assert bound.arguments["server_url"] == "https://example.com/hassette"

    def test_token_file_flag(self) -> None:
        _cmd, bound, _ = app.meta.parse_args(["--token-file", "/tmp/token", "status"])

        assert bound.arguments["token_file"] == Path("/tmp/token")

    def test_no_verify_ssl_flag_sets_false(self) -> None:
        _cmd, bound, _ = app.meta.parse_args(["--no-verify-ssl", "status"])

        assert bound.arguments["verify_ssl"] is False

    def test_verify_ssl_flag_absent_is_none(self) -> None:
        _cmd, bound, _ = app.meta.parse_args(["status"])

        assert bound.arguments.get("verify_ssl") is None


class TestHiddenFlags:
    def test_log_instance_hidden_from_help(self) -> None:
        """Log --help doesn't advertise --instance, since the flag only exists to reject itself."""
        buf = StringIO()
        app.help_print(["log"], console=Console(file=buf, width=200))

        help_text = buf.getvalue()
        assert "--author" in help_text
        assert "--instance" not in help_text

    def test_log_instance_still_parses(self) -> None:
        """Hidden --instance still binds, so cmd_log can reject it with a targeted usage error."""
        _cmd, bound, _ = app.parse_args(["log", "--instance", "0"])

        assert bound.arguments["instance"] == "0"


def test_timeline_converts_around_and_window() -> None:
    cmd, bound, _ = app.parse_args(["timeline", "--around", "2026-05-22T14:00:00Z", "--window", "2h", "--app", "porch"])

    assert cmd.__name__ == "cmd_timeline"
    assert (bound.arguments["around"], bound.arguments["window"], bound.arguments["app"]) == (
        1779458400.0,
        7200,
        "porch",
    )
