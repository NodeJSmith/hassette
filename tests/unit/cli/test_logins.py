"""The file ``hassette login`` keeps its logins in (src/hassette/cli/logins.py)."""

import stat
from pathlib import Path

import pytest

from hassette.cli.exceptions import SavedLoginsError
from hassette.cli.logins import SavedLogin, SavedLogins, load_logins, save_logins, server_key

LOGIN = SavedLogin(token="secret-token", created_by_login=True, verify_ssl=False)
NAS = "http://nas:8126"
PI = "http://pi:8126"


def test_round_trip_in_a_file_only_its_owner_can_read(logins_file: Path) -> None:
    logins = SavedLogins().with_login(NAS, LOGIN)

    save_logins(logins)

    assert load_logins() == logins
    assert stat.S_IMODE(logins_file.stat().st_mode) == 0o600
    assert [path.name for path in logins_file.parent.iterdir()] == [logins_file.name]


def test_no_file_means_no_logins() -> None:
    assert load_logins() == SavedLogins()


def test_logging_out_clears_the_default_only_for_that_server() -> None:
    both = SavedLogins().with_login(NAS, LOGIN).with_login(PI, LOGIN)

    assert both.default == PI
    assert both.without_login(NAS).default == PI
    assert both.without_login(PI).default is None
    assert set(both.without_login(PI).servers) == {NAS}


@pytest.mark.parametrize(
    "content",
    [
        "",
        "[]",
        '{"default": null}',
        '{"default": null, "servers": {"a": {"token": 1}}}',
        '{"default": null, "servers": {"a": {"token": 1, "created_by_login": true, "verify_ssl": true}}}',
        '{"default": 1, "servers": {}}',
    ],
)
def test_a_damaged_file_is_never_taken_for_no_logins(logins_file: Path, content: str) -> None:
    logins_file.parent.mkdir()
    logins_file.write_text(content, encoding="utf-8")

    with pytest.raises(SavedLoginsError, match="Delete the file and log in again"):
        load_logins()


def test_a_file_that_cannot_be_written_is_an_error(logins_file: Path) -> None:
    logins_file.parent.write_text("a file where the folder goes", encoding="utf-8")

    with pytest.raises(SavedLoginsError, match="Couldn't save the login"):
        save_logins(SavedLogins())


def test_token_stays_out_of_reprs() -> None:
    assert "secret-token" not in repr(SavedLogins().with_login(NAS, LOGIN))


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("https://alice:pw@Example.com:443/hassette/", "https://example.com/hassette"),
        ("http://example.com:80", "http://example.com"),
        ("http://[::1]:8126/", "http://[::1]:8126"),
    ],
)
def test_server_key(url: str, key: str) -> None:
    assert server_key(url) == key
