"""The logins ``hassette login`` saves on this computer: one API token per server, and the default server.

They live in one file that only this user can read, because the CLI often runs over SSH, in containers and in WSL,
where there is usually no system password store.
"""

import json
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import TypedDict

import platformdirs
from pydantic import TypeAdapter
from yarl import URL

from hassette.cli.exceptions import SavedLoginsError

LOGINS_FILENAME = "logins.json"
OWNER_ONLY_FILE_MODE = 0o600
OWNER_ONLY_DIR_MODE = 0o700


@dataclass(frozen=True)
class SavedLogin:
    """What is saved for one server."""

    # repr=False keeps the token out of tracebacks and debugger dumps.
    token: str = field(repr=False)

    created_by_login: bool
    """Whether ``hassette login`` created the token, so logging out can revoke it. False for a pasted one."""

    verify_ssl: bool
    """False when ``hassette login`` was given ``--no-verify-ssl``."""


@dataclass(frozen=True)
class SavedLogins:
    """The whole file. Servers are keyed by :func:`server_key`."""

    default: str | None = None
    """The server a command goes to when no flag or setting names one: the last one logged in to."""

    servers: Mapping[str, SavedLogin] = field(default_factory=dict)

    def with_login(self, base_url: str, login: SavedLogin) -> "SavedLogins":
        """A copy with ``login`` saved for its server, which becomes the default."""
        key = server_key(base_url)
        return SavedLogins(default=key, servers={**self.servers, key: login})

    def without_login(self, base_url: str) -> "SavedLogins":
        """A copy with the server's login removed, and no default if it was that server."""
        key = server_key(base_url)
        servers = {server: login for server, login in self.servers.items() if server != key}
        return replace(self, default=None if self.default == key else self.default, servers=servers)

    def get(self, base_url: str) -> SavedLogin | None:
        """The login saved for the server at ``base_url``."""
        return self.servers.get(server_key(base_url))


class LoginsFile(TypedDict):
    """What the file holds."""

    default: str | None
    servers: dict[str, SavedLogin]


LOGINS_FILE = TypeAdapter(LoginsFile)


def logins_path() -> Path:
    """Where the file is. Not in the versioned config folder, so logins outlive a major release."""
    return platformdirs.user_config_path("hassette") / LOGINS_FILENAME


def server_key(base_url: str) -> str:
    """The form of a server's URL its login is saved under: no userinfo, default port or trailing slash."""
    url = URL(base_url).with_user(None)
    if url.is_default_port():
        url = url.with_port(None)
    return str(url).rstrip("/")


def load_logins() -> SavedLogins:
    """Read the saved logins; none when the file doesn't exist.

    Raises:
        SavedLoginsError: The file can't be read, or something ``save_logins`` writes is missing or the wrong type.
    """
    path = logins_path()
    try:
        return SavedLogins(**LOGINS_FILE.validate_json(path.read_bytes(), strict=True))
    except FileNotFoundError:
        return SavedLogins()
    except OSError as exc:
        raise SavedLoginsError(f"Couldn't read the saved logins in {path}: {exc}") from exc
    except ValueError:
        # Not chained: pydantic's error quotes the file, tokens included.
        raise SavedLoginsError(f"The saved logins in {path} are damaged. Delete the file and log in again.") from None


def save_logins(logins: SavedLogins) -> None:
    """Replace the file, in one step, with one only this user can read.

    Raises:
        SavedLoginsError: The file can't be written. The old one is untouched.
    """
    path = logins_path()
    document = {"default": logins.default, "servers": {key: asdict(login) for key, login in logins.servers.items()}}
    temp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(mode=OWNER_ONLY_DIR_MODE, parents=True, exist_ok=True)
        temp_path.unlink(missing_ok=True)
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, OWNER_ONLY_FILE_MODE)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(document, file, indent=2)
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)
    except OSError as exc:
        raise SavedLoginsError(f"Couldn't save the login in {path}: {exc}") from exc
