"""Tests for CLIContext frozen dataclass and injection pipeline."""

import dataclasses
import json
from pathlib import Path
from typing import Annotated
from unittest.mock import patch

import pytest
from cyclopts import App, Parameter

import hassette.cli.output as cli_output
from hassette.cli.client import HassetteCLIClient, make_client
from hassette.cli.context import DEFAULT_CLI_CONTEXT, CLIContext, CLIContextParam
from hassette.config.config import HassetteConfig
from tests.unit.cli.conftest import REMOTE_SERVER_URL, CLIClientFactory


def make_client_from_context(ctx: CLIContext, config: HassetteConfig) -> HassetteCLIClient:
    """Run ``make_client(ctx)`` against ``config`` instead of a real on-disk configuration."""
    with patch("hassette.cli.client.HassetteConfig") as mock_config_cls:
        mock_config_cls.return_value = config
        mock_config_cls.model_config = {}
        return make_client(ctx)


class TestCLIContextDefaults:
    def test_defaults(self) -> None:
        ctx = CLIContext()
        assert ctx.json_mode is False
        assert ctx.debug_mode is False
        assert ctx.server_url is None
        assert ctx.token_file is None
        assert ctx.verify_ssl is None


class TestCLIContextFrozen:
    def test_frozen_raises_on_mutation(self) -> None:
        ctx = CLIContext()
        with pytest.raises(dataclasses.FrozenInstanceError):
            ctx.json_mode = True  # pyright: ignore[reportAttributeAccessIssue]


class TestMakeClientReceivesContext:
    def test_make_client_receives_json_mode(self, cli_client_factory: CLIClientFactory) -> None:
        client = make_client_from_context(CLIContext(json_mode=True), cli_client_factory.config)
        assert client.json_mode is True

    def test_make_client_receives_debug_mode(self, cli_client_factory: CLIClientFactory) -> None:
        client = make_client_from_context(CLIContext(debug_mode=True), cli_client_factory.config)
        assert client.debug_mode is True

    def test_make_client_no_args_raises_type_error(self) -> None:
        with pytest.raises(TypeError):
            make_client()  # pyright: ignore[reportCallIssue]

    def test_make_client_forwards_server_url_flag(self, cli_client_factory: CLIClientFactory) -> None:
        ctx = CLIContext(server_url=REMOTE_SERVER_URL)
        client = make_client_from_context(ctx, cli_client_factory.config)
        assert client.base_url == REMOTE_SERVER_URL
        assert client.is_loopback is False


class TestLauncherInjectsCtx:
    def test_launcher_injects_ctx(self) -> None:
        """Smoke test: verify ctx.json_mode=True is injected into the command when --json is passed.

        Mirrors the real launcher pattern: test_app.meta.default is the launcher,
        invoked via test_app.meta([...]) (same as the real entrypoint's app.meta()).
        """
        received: list[CLIContext] = []

        test_app = App(name="test")

        sub_app = App(name="cmd")
        test_app.command(sub_app)

        @sub_app.default
        def cmd_test(*, ctx: CLIContextParam = DEFAULT_CLI_CONTEXT) -> None:
            received.append(ctx)

        @test_app.meta.default
        def launcher(
            *tokens: Annotated[str, Parameter(show=False, allow_leading_hyphen=True)],
            json: Annotated[bool, Parameter(name=["--json"], negative=[])] = False,
        ) -> None:
            ctx = CLIContext(json_mode=json)
            command, bound, _ignored = test_app.parse_args(tokens)
            bound.arguments["ctx"] = ctx
            command(*bound.args, **bound.kwargs)

        # app.meta() raises SystemExit(0) on success (cyclopts behaviour); catch it.
        with pytest.raises(SystemExit) as exc_info:
            test_app.meta(["--json", "cmd"], exit_on_error=False)
        assert exc_info.value.code == 0

        assert len(received) == 1
        assert received[0].json_mode is True


class TestMakeClientConfigErrors:
    def test_invalid_config_is_a_usage_error_not_a_traceback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A malformed env value stops a client command with the config error, as ``hassette run`` reports it."""
        monkeypatch.setenv("HASSETTE__DATABASE", "not-json")

        with pytest.raises(SystemExit) as exc_info:
            make_client(CLIContext(json_mode=True, config_dir=tmp_path))

        assert exc_info.value.code == 1
        doc = json.loads(capsys.readouterr().out)
        assert doc["error"] is True
        assert doc["detail"].startswith("Invalid configuration: ")
        assert 'field "database"' in doc["detail"]

    def test_a_tolerant_client_connects_without_the_broken_files(self, tmp_path: Path) -> None:
        """``hassette status`` reports a rejected reload, so the same broken file must not stop it."""
        (tmp_path / "hassette.toml").write_text("[hassette.web_api]\nport = 'nope'\n", encoding="utf-8")
        ctx = CLIContext(config_dir=tmp_path, server_url=REMOTE_SERVER_URL)

        with patch.object(cli_output.stderr_console, "print") as warned:
            client = make_client(ctx, tolerate_invalid_config=True)

        assert client.display_url.startswith(REMOTE_SERVER_URL.rstrip("/"))
        assert "web_api.port" in warned.call_args.args[0]
