"""``hassette login``, ``logout`` and ``account`` against a real server and its account database (spec 193)."""

import io
import json
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from hassette_wire import MAX_PASSWORD_LENGTH, SystemStatusResponse
from rich.console import Console

import hassette.cli.output as cli_output
from hassette.cli.client import HassetteCLIClient, make_client
from hassette.cli.commands.account import cmd_account_create, cmd_account_set_password
from hassette.cli.commands.login import cmd_login, cmd_logout
from hassette.cli.context import CLIContext
from hassette.cli.exceptions import SavedLoginsError
from hassette.cli.logins import SavedLogins, load_logins
from hassette.config.config import HassetteConfig
from hassette.exceptions import ConfigError
from hassette.testing import make_test_config
from hassette.testing.config import WEB_API_TEST_TOKEN
from hassette.web.auth.service import WebAuth
from hassette.web.auth.store import AUTH_DB_FILENAME
from tests.support.uvicorn import start_uvicorn_server, stop_uvicorn_server
from tests.support.web_auth import TEST_PASSWORD, TEST_USERNAME, run_in_thread

JSON = CLIContext(json_mode=True)


@pytest.fixture
def server_url(auth_app) -> Iterator[str]:
    server, thread, port = start_uvicorn_server(auth_app)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        stop_uvicorn_server(server, thread)


@pytest.fixture(autouse=True)
def cli_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A user config folder, a data folder and a config of the test's own."""
    path = tmp_path / "user-config" / "logins.json"
    monkeypatch.setattr("hassette.cli.logins.logins_path", lambda: path)
    monkeypatch.setattr("hassette.cli.target.logins_path", lambda: path)
    use_config(monkeypatch, make_test_config(data_dir=tmp_path))
    return path


def use_config(monkeypatch: pytest.MonkeyPatch, config: HassetteConfig) -> None:
    for module in ("commands.login", "commands.account", "client"):
        monkeypatch.setattr(f"hassette.cli.{module}.load_client_config", lambda _ctx: config)


@pytest.fixture
def type_in(monkeypatch: pytest.MonkeyPatch):
    """Set what the next command reads from standard input."""
    return lambda text: monkeypatch.setattr(sys, "stdin", io.StringIO(text))


@pytest.fixture
def stderr(monkeypatch: pytest.MonkeyPatch) -> io.StringIO:
    """What the CLI prints to stderr, whose console is bound before pytest can capture it."""
    buffer = io.StringIO()
    monkeypatch.setattr(cli_output, "stderr_console", Console(file=buffer, width=200))
    return buffer


def token_names(auth: WebAuth) -> list[str]:
    return [token.name for token in run_in_thread(auth.store.list_tokens())]


def printed(capsys: pytest.CaptureFixture[str]) -> dict:
    return json.loads(capsys.readouterr().out)


class TestLogin:
    def test_the_next_plain_command_goes_there_signed_in(self, server_url: str, web_auth, type_in, capsys) -> None:
        type_in(f"{TEST_PASSWORD}\n")

        cmd_login(server_url, username=TEST_USERNAME, ctx=JSON)

        assert printed(capsys) == {"server": server_url, "logged_in": True, "default": True}
        client = make_client(JSON)
        assert client.get("/api/health", SystemStatusResponse).version
        client.close()
        assert len(token_names(web_auth)) == 2
        assert run_in_thread(count_sessions(web_auth)) == 0, "only the token is left behind"

    def test_logging_in_again_revokes_the_token_from_before(self, server_url: str, web_auth, type_in) -> None:
        for _ in range(2):
            type_in(TEST_PASSWORD)
            cmd_login(server_url, username=TEST_USERNAME, ctx=JSON)

        assert len(token_names(web_auth)) == 2, "the test's own token and one login"

    def test_a_wrong_password_saves_nothing(self, server_url: str, web_auth, type_in, capsys) -> None:
        type_in("wrong")

        with pytest.raises(SystemExit):
            cmd_login(server_url, username=TEST_USERNAME, ctx=JSON)

        assert printed(capsys)["detail"] == "Wrong username or password"
        assert load_logins().servers == {}

    def test_a_login_that_cannot_be_saved_leaves_no_token(
        self, server_url: str, web_auth, type_in, capsys, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        names_when_saving: list[str] = []

        def fail(_logins: SavedLogins) -> None:
            names_when_saving.extend(token_names(web_auth))
            raise SavedLoginsError("Couldn't save the login")

        monkeypatch.setattr("hassette.cli.commands.login.save_logins", fail)
        type_in(TEST_PASSWORD)

        with pytest.raises(SystemExit):
            cmd_login(server_url, username=TEST_USERNAME, ctx=JSON)

        assert "Couldn't save" in printed(capsys)["detail"]
        assert len(names_when_saving) == 2, "the token existed before the save failed"
        assert token_names(web_auth) == ["test token"]

    def test_says_so_when_the_unsaved_token_cannot_be_revoked(
        self, server_url: str, type_in, stderr, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fail(_logins: SavedLogins) -> None:
            raise SavedLoginsError("Couldn't save the login")

        monkeypatch.setattr("hassette.cli.commands.login.save_logins", fail)
        monkeypatch.setattr(HassetteCLIClient, "try_delete", lambda _self, _path: "HTTP 503")
        type_in(TEST_PASSWORD)

        with pytest.raises(SystemExit):
            cmd_login(server_url, username=TEST_USERNAME, ctx=JSON)

        assert "couldn't revoke the new token 'hassette login on" in stderr.getvalue()

    def test_a_configured_server_url_is_named_without_its_password(
        self, server_url: str, type_in, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        use_config(
            monkeypatch, make_test_config(data_dir=tmp_path, cli={"server_url": "http://jess:proxy-password@nas:8126"})
        )
        stdout = io.StringIO()
        monkeypatch.setattr(cli_output, "stdout_console", Console(file=stdout, width=200))
        type_in(TEST_PASSWORD)

        cmd_login(server_url, username=TEST_USERNAME, ctx=CLIContext())

        assert "cli.server_url" in stdout.getvalue()
        assert "proxy-password" not in stdout.getvalue()

    def test_an_overlong_password_is_a_usage_error(self, server_url: str, type_in, capsys) -> None:
        type_in("x" * (MAX_PASSWORD_LENGTH + 1))

        with pytest.raises(SystemExit):
            cmd_login(server_url, username=TEST_USERNAME, ctx=JSON)

        assert f"over {MAX_PASSWORD_LENGTH} characters" in printed(capsys)["detail"]

    def test_refuses_while_a_token_is_configured(
        self, server_url: str, type_in, capsys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        use_config(monkeypatch, make_test_config(data_dir=tmp_path, cli={"auth_token": "configured"}))
        type_in(TEST_PASSWORD)

        with pytest.raises(SystemExit):
            cmd_login(server_url, username=TEST_USERNAME, ctx=JSON)

        assert "HASSETTE__CLI__AUTH_TOKEN" in printed(capsys)["detail"]

    def test_pasted_token_is_checked_then_saved(self, server_url: str, web_auth, type_in, capsys) -> None:
        type_in("not a real token")
        with pytest.raises(SystemExit):
            cmd_login(server_url, with_token=True, ctx=JSON)
        assert load_logins().servers == {}

        type_in(f"{WEB_API_TEST_TOKEN}\n")
        cmd_login(server_url, with_token=True, ctx=JSON)

        login = load_logins().get(server_url)
        assert login is not None
        assert (login.token, login.created_by_login) == (WEB_API_TEST_TOKEN, False)

    def test_pasting_the_token_already_saved_does_not_revoke_it(self, server_url: str, web_auth, type_in) -> None:
        type_in(TEST_PASSWORD)
        cmd_login(server_url, username=TEST_USERNAME, ctx=JSON)
        login = load_logins().get(server_url)
        assert login is not None

        type_in(login.token)
        cmd_login(server_url, with_token=True, ctx=JSON)

        assert run_in_thread(web_auth.store.find_token(login.token)) is not None

    @pytest.mark.parametrize("command", [cmd_login, cmd_logout])
    def test_invalid_config_is_a_usage_error(self, command, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(_ctx: CLIContext) -> HassetteConfig:
            raise ConfigError("port must be a number")

        monkeypatch.setattr("hassette.cli.commands.login.load_client_config", fail)

        with pytest.raises(SystemExit):
            command("http://nas:8126", ctx=JSON)

        assert "port must be a number" in printed(capsys)["detail"]

    def test_a_script_must_name_the_user(self, server_url: str, type_in, capsys) -> None:
        type_in(TEST_PASSWORD)

        with pytest.raises(SystemExit):
            cmd_login(server_url, ctx=JSON)

        assert "--username is required" in printed(capsys)["detail"]


class TestLogout:
    def test_revokes_the_token_login_made(self, server_url: str, web_auth, type_in, capsys) -> None:
        type_in(TEST_PASSWORD)
        cmd_login(server_url, username=TEST_USERNAME, ctx=JSON)
        capsys.readouterr()

        cmd_logout(ctx=JSON)

        assert printed(capsys) == {"server": server_url, "logged_in": False, "token_revoked": True}
        assert token_names(web_auth) == ["test token"]
        assert load_logins().default is None

    def test_keeps_a_pasted_token_working(self, server_url: str, web_auth, type_in, capsys, stderr) -> None:
        type_in(WEB_API_TEST_TOKEN)
        cmd_login(server_url, with_token=True, ctx=JSON)
        capsys.readouterr()

        cmd_logout(ctx=JSON)

        assert printed(capsys)["token_revoked"] is False
        assert "still works" in stderr.getvalue()
        assert token_names(web_auth) == ["test token"]

    def test_an_unreachable_server_is_forgotten_with_a_warning(self, auth_app, type_in, capsys, stderr) -> None:
        server, thread, port = start_uvicorn_server(auth_app)
        type_in(TEST_PASSWORD)
        try:
            cmd_login(f"http://127.0.0.1:{port}", username=TEST_USERNAME, ctx=JSON)
        finally:
            stop_uvicorn_server(server, thread)
        capsys.readouterr()

        cmd_logout(ctx=JSON)

        assert printed(capsys)["token_revoked"] is False
        assert "couldn't revoke" in stderr.getvalue()
        assert load_logins().servers == {}


class TestAccount:
    def test_create_then_reset(self, tmp_path: Path, monkeypatch, type_in, capsys) -> None:
        data_dir = tmp_path / "server" / "data"
        use_config(monkeypatch, make_test_config(data_dir=data_dir))
        path = str(data_dir / AUTH_DB_FILENAME)

        type_in("first password")
        cmd_account_create(username="jess", ctx=JSON)
        assert printed(capsys) == {"created": True, "username": "jess", "file": path}

        with pytest.raises(SystemExit):
            cmd_account_create(username="jess", ctx=JSON)
        assert f"already an account in {path}" in printed(capsys)["detail"]

        type_in("second password")
        cmd_account_set_password(ctx=JSON)
        assert printed(capsys)["file"] == path

    def test_reset_in_the_wrong_folder_fails_and_makes_no_file(
        self, tmp_path: Path, monkeypatch, type_in, capsys
    ) -> None:
        use_config(monkeypatch, make_test_config(data_dir=tmp_path / "wrong"))
        type_in("new password")

        with pytest.raises(SystemExit):
            cmd_account_set_password(ctx=JSON)

        assert str(tmp_path / "wrong" / AUTH_DB_FILENAME) in printed(capsys)["detail"]
        assert not (tmp_path / "wrong" / AUTH_DB_FILENAME).exists()

    def test_reset_works_beside_a_running_server(self, server_url: str, web_auth, type_in, capsys) -> None:
        type_in("a new password")
        cmd_account_set_password(ctx=JSON)
        type_in("a new password")

        cmd_login(server_url, username=TEST_USERNAME, ctx=JSON)

        assert load_logins().get(server_url) is not None

    def test_short_password_is_refused(self, tmp_path: Path, monkeypatch, type_in, capsys) -> None:
        use_config(monkeypatch, make_test_config(data_dir=tmp_path / "new"))
        type_in("short")

        with pytest.raises(SystemExit):
            cmd_account_create(username="jess", ctx=JSON)

        assert "at least 8 characters" in printed(capsys)["detail"]


async def count_sessions(auth: WebAuth) -> int:
    row = await auth.store.fetch_one("SELECT count(*) FROM sessions")
    assert row is not None
    return row[0]
