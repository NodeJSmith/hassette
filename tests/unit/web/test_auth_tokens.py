"""Unit tests for web API auth token resolution: explicit config, existing token file,
freshly generated token, corrupt-file recovery, and distinct per-branch logging.
"""

import logging
import stat
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pydantic import SecretStr

from hassette.config.web_models import WebApiConfig
from hassette.exceptions import AuthTokenWriteError
from hassette.web.auth.tokens import (
    TOKEN_FILENAME,
    resolve_auth_token,
    token_generated_message,
    web_api_token_path,
)


def _make_config(**overrides: Any) -> WebApiConfig:
    return WebApiConfig.model_validate(overrides)


class TestResolveAuthTokenExplicitConfig:
    def test_uses_configured_token_without_touching_disk(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        config = _make_config(auth_token=SecretStr("configured-token-value"))

        with caplog.at_level("INFO", logger="hassette.web.auth.tokens"):
            token = resolve_auth_token(config, tmp_path, addon_runtime=False)

        assert token == "configured-token-value"
        assert not (tmp_path / TOKEN_FILENAME).exists()

        messages = [r.message for r in caplog.records]
        assert any("configured" in m.lower() for m in messages), messages

    @pytest.mark.parametrize("blank_value", ["", "   ", "\t\n"])
    def test_blank_configured_token_falls_back_to_generation(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, blank_value: str
    ) -> None:
        config = _make_config(auth_token=SecretStr(blank_value))

        with caplog.at_level("INFO", logger="hassette.web.auth.tokens"):
            token = resolve_auth_token(config, tmp_path, addon_runtime=False)

        assert token != blank_value
        assert len(token) > 32  # secrets.token_urlsafe(32) produces a 43-char string
        assert (tmp_path / TOKEN_FILENAME).exists()

        messages = [r.message for r in caplog.records]
        assert any("blank" in m.lower() for m in messages), messages
        assert any("generated" in m.lower() for m in messages), messages


class TestResolveAuthTokenExistingFile:
    def test_loads_existing_token_file(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        token_path = tmp_path / TOKEN_FILENAME
        token_path.write_text("existing-token-value\n", encoding="utf-8")
        config = _make_config()

        with caplog.at_level("INFO", logger="hassette.web.auth.tokens"):
            token = resolve_auth_token(config, tmp_path, addon_runtime=False)

        assert token == "existing-token-value"

        messages = [r.message for r in caplog.records]
        assert any("existing" in m.lower() and str(token_path) in m for m in messages), messages


class TestResolveAuthTokenGenerated:
    def test_generates_persists_and_logs_url(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        config = _make_config(host="127.0.0.1", port=8126)

        with caplog.at_level("INFO", logger="hassette.web.auth.tokens"):
            token = resolve_auth_token(config, tmp_path, addon_runtime=False)

        token_path = tmp_path / TOKEN_FILENAME
        assert token_path.exists()
        assert token_path.read_text(encoding="utf-8") == token
        assert len(token) > 32  # secrets.token_urlsafe(32) produces a 43-char string

        mode = stat.S_IMODE(token_path.stat().st_mode)
        assert mode == 0o600, f"expected mode 0600, got {oct(mode)}"

        messages = [r.message for r in caplog.records]
        generated_messages = [m for m in messages if "generated" in m.lower()]
        assert generated_messages, messages
        assert any("http://127.0.0.1:8126" in m for m in generated_messages), generated_messages

    @pytest.mark.parametrize(
        ("configured_host", "expected_host_in_url"),
        [
            ("0.0.0.0", "127.0.0.1"),
            ("::", "[::1]"),
        ],
    )
    def test_bind_all_host_logs_dialable_login_url(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
        configured_host: str,
        expected_host_in_url: str,
    ) -> None:
        """A bind-all ``host`` (0.0.0.0/::) must not appear verbatim in the logged login URL —
        an operator can't dial it. Regression test for the substitution `resolve_auth_token`
        applies via `hassette.utils.net_utils.format_host`.
        """
        config = _make_config(host=configured_host, port=8126)

        with caplog.at_level("INFO", logger="hassette.web.auth.tokens"):
            resolve_auth_token(config, tmp_path, addon_runtime=False)

        messages = [r.message for r in caplog.records]
        generated_messages = [m for m in messages if "generated" in m.lower()]
        assert generated_messages, messages
        assert any(f"http://{expected_host_in_url}:8126" in m for m in generated_messages), generated_messages
        assert not any(f"http://{configured_host}:8126" in m for m in generated_messages), generated_messages

    def test_no_leftover_temp_file(self, tmp_path: Path) -> None:
        config = _make_config()
        resolve_auth_token(config, tmp_path, addon_runtime=False)

        remaining = {p.name for p in tmp_path.iterdir()}
        assert remaining == {TOKEN_FILENAME}, remaining

    def test_write_failure_raises_named_exception(self, tmp_path: Path) -> None:
        config = _make_config()

        with (
            patch("hassette.web.auth.tokens.os.open", side_effect=OSError("disk full")),
            pytest.raises(AuthTokenWriteError) as exc_info,
        ):
            resolve_auth_token(config, tmp_path, addon_runtime=False)

        err = exc_info.value
        assert err.path == tmp_path / TOKEN_FILENAME
        assert isinstance(err.original_error, OSError)
        assert str(tmp_path / TOKEN_FILENAME) in str(err)
        assert "disk full" in str(err)

        # No token file should have been left behind by the failed write.
        assert not (tmp_path / TOKEN_FILENAME).exists()


class TestTokenGeneratedMessage:
    def test_default_message_names_login_url(self) -> None:
        message = token_generated_message(Path("/data/.web_api_token"), "http://127.0.0.1:8126", addon_runtime=False)

        assert message == (
            "Generated new web API auth_token, written to /data/.web_api_token. Open http://127.0.0.1:8126 to log in."
        )

    def test_addon_message_points_at_ingress(self) -> None:
        message = token_generated_message(Path("/config/.web_api_token"), "http://127.0.0.1:8126", addon_runtime=True)

        assert message == (
            "Generated new web API auth_token, written to /config/.web_api_token. Open Hassette from the Home "
            'Assistant sidebar or the add-on\'s "Open Web UI" button; the token is only needed for the hassette '
            "CLI or a published port."
        )

    def test_addon_runtime_still_generates_and_persists_token(self, tmp_path: Path) -> None:
        generated = resolve_auth_token(_make_config(), tmp_path, addon_runtime=True)

        token_path = tmp_path / TOKEN_FILENAME
        assert token_path.read_text(encoding="utf-8") == generated
        assert len(generated) > 32


class TestResolveAuthTokenCorruptFile:
    def test_empty_file_falls_back_to_generation(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        token_path = tmp_path / TOKEN_FILENAME
        token_path.write_text("", encoding="utf-8")
        config = _make_config()

        with caplog.at_level("INFO", logger="hassette.web.auth.tokens"):
            token = resolve_auth_token(config, tmp_path, addon_runtime=False)

        assert token  # a fresh token was generated
        assert token_path.read_text(encoding="utf-8") == token

        error_records = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert error_records, "expected an ERROR log line for the corrupt/empty token file"
        assert any(str(token_path) in r.message for r in error_records), [r.message for r in error_records]

        # Resolution still succeeds and reaches the "generated" branch, not a crash.
        info_records = [r for r in caplog.records if r.levelno == logging.INFO]
        assert any("generated" in r.message.lower() for r in info_records), [r.message for r in info_records]

    def test_undecodable_content_falls_back_to_generation(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        token_path = tmp_path / TOKEN_FILENAME
        token_path.write_bytes(b"\xff\xfe\x00garbage-not-utf8")
        config = _make_config()

        with caplog.at_level("ERROR", logger="hassette.web.auth.tokens"):
            token = resolve_auth_token(config, tmp_path, addon_runtime=False)

        assert token
        error_records = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert error_records, "expected an ERROR log line for undecodable token file content"

    def test_corrupt_file_does_not_raise(self, tmp_path: Path) -> None:
        """Resolution succeeds (returns) rather than propagating an exception."""
        token_path = tmp_path / TOKEN_FILENAME
        token_path.write_text("", encoding="utf-8")
        config = _make_config()

        token = resolve_auth_token(config, tmp_path, addon_runtime=False)

        assert isinstance(token, str)
        assert token


class TestResolveAuthTokenDistinctLogMessages:
    def test_all_three_branches_produce_distinct_messages(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Each resolution branch logs a distinct, identifiable INFO message."""
        messages: list[str] = []

        with caplog.at_level("INFO", logger="hassette.web.auth.tokens"):
            resolve_auth_token(
                _make_config(auth_token=SecretStr("explicit-value")), tmp_path / "a", addon_runtime=False
            )
        messages.append(next(r.message for r in caplog.records if r.levelno == logging.INFO))
        caplog.clear()

        existing_dir = tmp_path / "b"
        existing_dir.mkdir()
        (existing_dir / TOKEN_FILENAME).write_text("pre-existing-value", encoding="utf-8")
        with caplog.at_level("INFO", logger="hassette.web.auth.tokens"):
            resolve_auth_token(_make_config(), existing_dir, addon_runtime=False)
        messages.append(next(r.message for r in caplog.records if r.levelno == logging.INFO))
        caplog.clear()

        with caplog.at_level("INFO", logger="hassette.web.auth.tokens"):
            resolve_auth_token(_make_config(), tmp_path / "c", addon_runtime=False)
        messages.append(next(r.message for r in caplog.records if r.levelno == logging.INFO))
        caplog.clear()

        assert len(set(messages)) == 3, f"expected 3 distinct messages, got: {messages}"


class TestResolveAuthTokenConfiguredTokenFile:
    """``web_api.token_file`` moves the file the resolver reads and writes."""

    def test_generates_at_configured_path_with_mode_0600(self, tmp_path: Path) -> None:
        token_path = tmp_path / "config" / ".web_api_token"
        data_dir = tmp_path / "data"
        config = _make_config(token_file=token_path)

        token = resolve_auth_token(config, data_dir, addon_runtime=False)

        assert token_path.read_text(encoding="utf-8") == token
        assert stat.S_IMODE(token_path.stat().st_mode) == 0o600
        assert not (data_dir / TOKEN_FILENAME).exists()

    def test_reads_existing_file_at_configured_path(self, tmp_path: Path) -> None:
        token_path = tmp_path / "token"
        token_path.write_text("configured-file-token\n", encoding="utf-8")
        (tmp_path / TOKEN_FILENAME).write_text("data-dir-token", encoding="utf-8")

        token = resolve_auth_token(_make_config(token_file=token_path), tmp_path, addon_runtime=False)

        assert token == "configured-file-token"

    def test_empty_configured_file_is_replaced_in_place(self, tmp_path: Path) -> None:
        token_path = tmp_path / "token"
        token_path.write_text("", encoding="utf-8")

        token = resolve_auth_token(_make_config(token_file=token_path), tmp_path, addon_runtime=False)

        assert token
        assert token_path.read_text(encoding="utf-8") == token
        assert not (tmp_path / TOKEN_FILENAME).exists()

    def test_unset_token_file_keeps_data_dir_default(self) -> None:
        config = _make_config()

        assert config.token_file is None
        assert web_api_token_path(config, Path("/srv/data")) == Path("/srv/data") / TOKEN_FILENAME

    def test_configured_auth_token_wins_and_warns_without_logging_the_value(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        token_path = tmp_path / "token"
        token_path.write_text("file-token", encoding="utf-8")
        caplog.set_level(logging.INFO, logger="hassette.web.auth.tokens")

        token = resolve_auth_token(
            _make_config(auth_token=SecretStr("configured-secret-value"), token_file=token_path),
            tmp_path,
            addon_runtime=False,
        )

        assert token == "configured-secret-value"
        assert token_path.read_text(encoding="utf-8") == "file-token"
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert any(str(token_path) in m for m in warnings), warnings
        assert all("configured-secret-value" not in r.getMessage() for r in caplog.records)

    def test_configured_auth_token_without_token_file_does_not_warn(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level("WARNING", logger="hassette.web.auth.tokens"):
            resolve_auth_token(
                _make_config(auth_token=SecretStr("configured-secret-value")), tmp_path, addon_runtime=False
            )

        assert not caplog.records

    def test_token_file_pointing_at_a_directory_fails_startup_naming_it(self, tmp_path: Path) -> None:
        token_dir = tmp_path / "not-a-file"
        token_dir.mkdir()

        with pytest.raises(AuthTokenWriteError) as exc_info:
            resolve_auth_token(_make_config(token_file=token_dir), tmp_path, addon_runtime=False)

        assert exc_info.value.path == token_dir
