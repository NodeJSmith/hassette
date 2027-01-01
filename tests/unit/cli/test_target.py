"""Unit tests for CLI target and credential resolution (src/hassette/cli/target.py).

Pure-function tests — no HTTP client needed. Path-prefix composition is verified against a
real ``httpx2.Client`` (no transport/network involved) since that is the actual mechanism the
URL normalization behavior depends on.
"""

from pathlib import Path

import httpx2 as httpx
import pytest

from hassette.cli.exceptions import (
    CredentialResolutionError,
    SavedLoginsError,
    ServerUrlApiSuffixError,
    ServerUrlError,
    ServerUrlHostRequiredError,
    ServerUrlParseError,
    ServerUrlSchemeRequiredError,
)
from hassette.cli.logins import SavedLogin, SavedLogins, save_logins
from hassette.cli.target import (
    AUTHORIZATION_CONFLICT_MESSAGE,
    ResolvedCredential,
    resolve_cli_auth_token,
    resolve_connection,
    resolve_server_target,
)
from hassette.config.config import HassetteConfig
from tests.unit.cli.conftest import REMOTE_SERVER_URL, REMOTE_SERVER_URL_BARE, make_cli_config

USERINFO_SERVER_URL = "https://alice:secret@example.com"
PASSWORD_ONLY_USERINFO_SERVER_URL = "https://:hunter2@example.com"
USERNAME_ONLY_USERINFO_SERVER_URL = "https://alice@example.com"

LOCAL_URL = "http://127.0.0.1:8126"


def make_login(token: str, *, verify_ssl: bool = True) -> SavedLogin:
    return SavedLogin(token=token, created_by_login=True, verify_ssl=verify_ssl)


# Target resolution precedence


class TestServerTargetPrecedence:
    def test_flag_wins_over_config_and_derived(self, tmp_path: Path) -> None:
        config = make_cli_config(
            data_dir=tmp_path, host="127.0.0.1", port=8126, cli_server_url="https://config.example.com"
        )
        target = resolve_server_target(config, server_url_flag="https://flag.example.com")
        assert target.base_url == "https://flag.example.com"

    def test_config_wins_over_derived(self, tmp_path: Path) -> None:
        config = make_cli_config(
            data_dir=tmp_path, host="127.0.0.1", port=8126, cli_server_url="https://config.example.com"
        )
        target = resolve_server_target(config)
        assert target.base_url == "https://config.example.com"

    def test_no_flag_no_config_derives_from_web_api(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path, host="192.168.1.5", port=9000)
        target = resolve_server_target(config)
        assert target.base_url == "http://192.168.1.5:9000"

    def test_blank_config_server_url_falls_through_to_derived(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path, host="127.0.0.1", port=8126, cli_server_url="   ")
        target = resolve_server_target(config)
        assert target.base_url == "http://127.0.0.1:8126"

    def test_derived_matches_existing_bind_all_substitution(self, tmp_path: Path) -> None:
        """The derived branch must stay byte-identical to today's f-string construction."""
        config = make_cli_config(data_dir=tmp_path, host="0.0.0.0", port=8126)
        target = resolve_server_target(config)
        assert target.base_url == "http://127.0.0.1:8126"

        config_v6 = make_cli_config(data_dir=tmp_path, host="::", port=8080)
        target_v6 = resolve_server_target(config_v6)
        assert target_v6.base_url == "http://[::1]:8080"

    def test_verify_ssl_flag_overrides_config(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path, cli_verify_ssl=True)
        target = resolve_server_target(config, verify_ssl_flag=False)
        assert target.verify_ssl is False

    def test_verify_ssl_defaults_to_config_value(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path, cli_verify_ssl=False)
        target = resolve_server_target(config)
        assert target.verify_ssl is False


# URL normalization and composition


class TestUrlNormalization:
    def test_path_prefix_composes_with_command_paths(self, tmp_path: Path) -> None:
        """The base_url, joined by httpx2, produces the expected full request URL."""
        config = make_cli_config(data_dir=tmp_path)
        target = resolve_server_target(config, server_url_flag=REMOTE_SERVER_URL)
        client = httpx.Client(base_url=target.base_url)
        request = client.build_request("GET", "/api/health")
        assert str(request.url) == "https://example.com/hassette/api/health"

    def test_ipv6_literal_round_trips_bracketed_and_is_loopback(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path)
        target = resolve_server_target(config, server_url_flag="http://[::1]:8126")
        assert target.base_url == "http://[::1]:8126"
        assert target.is_loopback is True

    def test_trailing_slash_normalized_away(self, tmp_path: Path) -> None:
        """With and without a trailing slash produce identical base URLs."""
        config = make_cli_config(data_dir=tmp_path)
        with_slash = resolve_server_target(config, server_url_flag=f"{REMOTE_SERVER_URL}/")
        without_slash = resolve_server_target(config, server_url_flag=REMOTE_SERVER_URL)
        assert with_slash.base_url == without_slash.base_url == REMOTE_SERVER_URL

    def test_query_string_and_fragment_stripped(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path)
        target = resolve_server_target(config, server_url_flag="https://example.com/hassette?x=1#frag")
        assert target.base_url == REMOTE_SERVER_URL

    def test_non_loopback_host_classified_correctly(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path)
        target = resolve_server_target(config, server_url_flag=REMOTE_SERVER_URL_BARE)
        assert target.is_loopback is False

    def test_loopback_hostname_classified_correctly(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path)
        target = resolve_server_target(config, server_url_flag="http://localhost:8126")
        assert target.is_loopback is True


# URL validation


class TestUrlValidation:
    def test_scheme_less_url_raises_naming_offending_value(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path)
        with pytest.raises(ServerUrlSchemeRequiredError) as exc_info:
            resolve_server_target(config, server_url_flag="example.com/hassette")
        assert "example.com/hassette" in str(exc_info.value)

    def test_api_suffix_url_raises_naming_corrected_form(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path)
        with pytest.raises(ServerUrlApiSuffixError) as exc_info:
            resolve_server_target(config, server_url_flag="https://hassette.example.com/hassette/api")
        message = str(exc_info.value)
        assert "https://hassette.example.com/hassette" in message
        assert "hassette.example.com/hassette/api" in message

    def test_bare_api_suffix_url_raises(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path)
        with pytest.raises(ServerUrlApiSuffixError) as exc_info:
            resolve_server_target(config, server_url_flag="https://example.com/api")
        assert REMOTE_SERVER_URL_BARE in str(exc_info.value)

    def test_api_suffix_with_trailing_slash_also_raises(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path)
        with pytest.raises(ServerUrlApiSuffixError):
            resolve_server_target(config, server_url_flag="https://example.com/hassette/api/")


# URL validation: distinct failure modes get distinct exception types


class TestUrlValidationFailureModes:
    def test_non_numeric_port_raises_parse_error(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path)
        with pytest.raises(ServerUrlParseError, match=r"host:notnum"):
            resolve_server_target(config, server_url_flag="https://host:notnum")

    def test_invalid_ipv6_brackets_raises_parse_error(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path)
        with pytest.raises(ServerUrlParseError, match=r"\[bad\]"):
            resolve_server_target(config, server_url_flag="http://[bad]")

    def test_non_http_scheme_raises_scheme_required(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path)
        with pytest.raises(ServerUrlSchemeRequiredError, match=r"ftp://host"):
            resolve_server_target(config, server_url_flag="ftp://host")

    def test_missing_host_raises_host_required(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path)
        with pytest.raises(ServerUrlHostRequiredError, match=r"https:///foo"):
            resolve_server_target(config, server_url_flag="https:///foo")


# Credential precedence chain


class TestCredentialPrecedence:
    def test_configured_token_beats_a_saved_login(self, tmp_path: Path) -> None:
        save_logins(SavedLogins().with_login(LOCAL_URL, make_login("saved-token")))
        config = make_cli_config(data_dir=tmp_path, cli_auth_token="configured-token")
        assert resolve_attached_credential(config).token == "configured-token"

    @pytest.mark.parametrize("server_url", [None, LOCAL_URL, f"{LOCAL_URL}/", REMOTE_SERVER_URL_BARE])
    def test_configured_token_goes_to_any_target(self, tmp_path: Path, server_url: str | None) -> None:
        config = make_cli_config(data_dir=tmp_path, cli_auth_token="cli-token")
        result = resolve_cli_auth_token(config, resolve_server_target(config, server_url_flag=server_url))
        assert result is not None
        assert result.token == "cli-token"

    @pytest.mark.parametrize("cli_auth_token", [None, "   "])
    def test_no_source_returns_none(self, tmp_path: Path, cli_auth_token: str | None) -> None:
        config = make_cli_config(data_dir=tmp_path, cli_auth_token=cli_auth_token)
        assert resolve_cli_auth_token(config, resolve_server_target(config)) is None


class TestSavedLogin:
    """A saved login is sent only to its own server."""

    @pytest.fixture(autouse=True)
    def saved(self) -> None:
        save_logins(SavedLogins().with_login("https://nas.example.com/hassette/", make_login("nas-token")))

    @pytest.mark.parametrize(
        ("server_url", "token"),
        [
            ("https://nas.example.com/hassette", "nas-token"),
            ("https://NAS.example.com:443/hassette/", "nas-token"),
            ("http://nas.example.com/hassette", None),
            ("https://nas.example.com:8126/hassette", None),
            ("https://nas.example.com", None),
            (LOCAL_URL, None),
        ],
    )
    def test_matched_by_server(self, tmp_path: Path, server_url: str, token: str | None) -> None:
        config = make_cli_config(data_dir=tmp_path)
        result = resolve_cli_auth_token(config, resolve_server_target(config, server_url_flag=server_url))
        assert (result.token if result else None) == token

    def test_last_login_is_the_default_server(self, tmp_path: Path) -> None:
        assert resolve_server_target(make_cli_config(data_dir=tmp_path)).base_url == "https://nas.example.com/hassette"

    def test_cli_server_url_beats_the_default(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path, cli_server_url=REMOTE_SERVER_URL)
        assert resolve_server_target(config).base_url == REMOTE_SERVER_URL

    def test_names_the_file(self, tmp_path: Path, logins_file: Path) -> None:
        source = resolve_attached_credential(make_cli_config(data_dir=tmp_path)).source
        assert source == f"hassette login (saved in {logins_file})"

    def test_damaged_file_is_an_error_naming_it(self, tmp_path: Path, logins_file: Path) -> None:
        logins_file.write_text("{}", encoding="utf-8")
        with pytest.raises(SavedLoginsError, match="damaged") as exc_info:
            resolve_server_target(make_cli_config(data_dir=tmp_path))
        assert str(logins_file) in str(exc_info.value)


class TestSavedLoginTlsCheck:
    """``hassette login --no-verify-ssl`` carries over to the commands that use the login."""

    @pytest.fixture(autouse=True)
    def saved(self) -> None:
        save_logins(SavedLogins().with_login(REMOTE_SERVER_URL, make_login("saved-token", verify_ssl=False)))

    @pytest.mark.parametrize(
        ("flag", "verify", "warns"), [(None, False, True), (True, True, False), (False, False, False)]
    )
    def test_flag_beats_the_login(self, tmp_path: Path, flag: bool | None, verify: bool, warns: bool) -> None:
        connection = resolve_connection(make_cli_config(data_dir=tmp_path), verify_ssl_flag=flag)
        assert connection.target.verify_ssl is verify
        assert (connection.insecure_source is not None) is warns

    def test_a_command_using_a_configured_token_still_checks(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path, cli_auth_token="configured-token")
        assert resolve_connection(config).target.verify_ssl is True


# Credential content validation


class TestCredentialHeaderSafety:
    @pytest.mark.parametrize("token", ["tok\x01en", "caf\u00e9-token"])
    def test_unsendable_token_raises_naming_its_source(self, tmp_path: Path, token: str) -> None:
        config = make_cli_config(data_dir=tmp_path, cli_auth_token=token)
        target = resolve_server_target(config)
        with pytest.raises(CredentialResolutionError, match=r"cli\.auth_token \(or HASSETTE__CLI__AUTH_TOKEN\)"):
            resolve_cli_auth_token(config, target)


# Server URL userinfo vs bearer token


class TestUserinfoTokenConflict:
    """Token-only behavior is pinned by ``TestCredentialPrecedence.test_configured_token_goes_to_any_target``."""

    @pytest.mark.parametrize(
        "server_url",
        [USERINFO_SERVER_URL, PASSWORD_ONLY_USERINFO_SERVER_URL, USERNAME_ONLY_USERINFO_SERVER_URL],
        ids=["user-and-password", "password-only", "username-only"],
    )
    def test_userinfo_with_resolved_token_raises(self, tmp_path: Path, server_url: str) -> None:
        config = make_cli_config(data_dir=tmp_path, cli_auth_token="cli-token")
        target = resolve_server_target(config, server_url_flag=server_url)
        with pytest.raises(CredentialResolutionError) as exc_info:
            resolve_cli_auth_token(config, target)
        assert str(exc_info.value) == AUTHORIZATION_CONFLICT_MESSAGE
        assert AUTHORIZATION_CONFLICT_MESSAGE == (
            "server_url carries user:password credentials and a hassette token is also configured; "
            "a request can carry only one Authorization header. Remove one of them."
        )

    def test_userinfo_without_token_returns_none(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path)
        target = resolve_server_target(config, server_url_flag=USERINFO_SERVER_URL)
        assert resolve_cli_auth_token(config, target) is None


def resolve_attached_credential(config: HassetteConfig) -> ResolvedCredential:
    """Resolve the credential the CLI attaches for ``config``'s default target, asserting one resolved."""
    result = resolve_cli_auth_token(config, resolve_server_target(config))
    assert result is not None
    return result


@pytest.mark.parametrize(
    "server_url",
    [
        "https://alice:hunter2@example.com/api",
        "https://alice:hunter2@example.com:port",
        "ftp://alice:hunter2@example.com",
        "alice:hunter2@example.com",
    ],
)
def test_url_errors_leave_out_the_password(server_url: str, tmp_path: Path) -> None:
    with pytest.raises(ServerUrlError) as exc_info:
        resolve_server_target(make_cli_config(data_dir=tmp_path), server_url_flag=server_url)

    assert "hunter2" not in str(exc_info.value)
    assert "example.com" in str(exc_info.value)
