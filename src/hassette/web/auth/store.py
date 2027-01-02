"""``AuthStore``: the account, its signed-in browsers and the API tokens, kept in ``hassette-auth.db`` (spec 193).

The file is owned state: never deleted, moved or recreated. When it can't be used, hassette and its apps keep running
and looking anything up or changing it raises ``AuthStoreUnavailableError``, which the web API answers with a 503.

Session ids and API tokens are long random values, so they're stored as plain SHA-256 hashes. The add-on's own token is
the exception: it is also stored readable, so the same one can be announced on every start.

``hassette account`` opens the same file from its own process, so nothing read here may be cached.
"""

import asyncio
import contextlib
import hashlib
import os
import secrets
import sqlite3
import typing
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from logging import getLogger
from pathlib import Path
from typing import Any, Literal

import aiosqlite
from whenever import Instant

from hassette.const.misc import SECONDS_PER_DAY, SECONDS_PER_HOUR
from hassette.exceptions.storage import AuthStoreUnavailableError, StoreRefusedError
from hassette.utils.aiosqlite_utils import close_connection_pair, stop_connection_sync
from hassette.utils.async_utils import finish_even_if_cancelled
from hassette.utils.owned_file import OwnedFileFormat, open_owned_file

LOGGER = getLogger(__name__)

AUTH_DB_FILENAME = "hassette-auth.db"
"""The auth file's name; it lives in ``data_dir``."""

OWNER_ONLY_MODE = 0o600

SESSION_LIFETIME_SECONDS = 30 * SECONDS_PER_DAY
"""How long after its last use a session still works."""

LAST_USED_SAVE_SECONDS = SECONDS_PER_HOUR
"""The least time between two saves of one session's or token's last use."""

SECRET_BYTES = 32
"""Bytes of randomness in a session id or an API token."""

API_TOKEN_PREFIX = "hassette_"  # noqa: S105 - a prefix, not a credential
"""Starts every generated API token, so one found in a file or a log says what it is."""

ADDON_TOKEN_NAME = "Home Assistant add-on"  # noqa: S105 - a display name, not a credential

AUTH_FILE_FORMAT = OwnedFileFormat(
    store="auth",
    table="account",
    supported_version=1,
    schema=(
        # At most one row. reset_count goes up in the same write as a password reset from the command line, which is
        # how a running server notices one.
        "CREATE TABLE IF NOT EXISTS account ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), username TEXT NOT NULL, password_hash TEXT NOT NULL, "
        "created_at INTEGER NOT NULL, reset_count INTEGER NOT NULL DEFAULT 0)",
        # AUTOINCREMENT never reuses an id, so an open connection's credential can't come to mean a newer one.
        "CREATE TABLE IF NOT EXISTS sessions ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, secret_hash TEXT NOT NULL UNIQUE, "
        "created_at INTEGER NOT NULL, last_used_at INTEGER NOT NULL)",
        # addon_secret is the readable add-on token. 'addon_next' is a replacement that Supervisor hasn't accepted yet.
        "CREATE TABLE IF NOT EXISTS api_tokens ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, secret_hash TEXT NOT NULL UNIQUE, "
        "role TEXT NOT NULL CHECK (role IN ('user', 'addon', 'addon_next')), addon_secret TEXT, "
        "created_at INTEGER NOT NULL, last_used_at INTEGER)",
        "CREATE UNIQUE INDEX IF NOT EXISTS one_token_per_addon_role ON api_tokens (role) WHERE role != 'user'",
    ),
)

CredentialKind = Literal["session", "token"]

CREDENTIAL_TABLES: dict[CredentialKind, str] = {"session": "sessions", "token": "api_tokens"}


@dataclass(frozen=True, slots=True)
class Credential:
    """Which stored session or API token let a caller in."""

    kind: CredentialKind
    id: int


@dataclass(frozen=True, slots=True)
class Account:
    """The server's one account."""

    username: str
    password_hash: str
    reset_count: int


@dataclass(frozen=True, slots=True)
class ApiToken:
    """A stored API token, without its value."""

    id: int
    name: str
    is_addon: bool
    created_at: int
    last_used_at: int | None


@dataclass(frozen=True, slots=True)
class AddonToken:
    """An add-on token with its value, for announcing it to Supervisor."""

    id: int
    secret: str


class AuthStore:
    """Owns the connection to ``hassette-auth.db``.

    Every read and write raises ``AuthStoreUnavailableError`` while the file can't be used, except ``save_last_used()``,
    which only logs it.
    """

    path: Path

    conn: aiosqlite.Connection | None
    """The one connection, open from a successful ``open()`` until ``close()``."""

    write_lock: asyncio.Lock
    """Held for each write, since every write shares the one connection's transaction."""

    CONN_ATTRS = ("conn",)

    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn = None
        self.write_lock = asyncio.Lock()

    async def open(self) -> None:
        """Open the file, creating it when it's missing, and make it readable only by its owner.

        Does nothing when it's already open.

        Raises:
            AuthStoreUnavailableError: The file couldn't be opened. The message names it and says how to recover.
        """
        if self.conn is not None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            restrict_to_owner(self.path)
            self.conn, _ = await open_owned_file(self.path, AUTH_FILE_FORMAT, read_nothing, None)
        except StoreRefusedError as exc:
            raise AuthStoreUnavailableError(f"{exc}\n  {exc.suggestion}") from exc
        except (OSError, sqlite3.Error) as exc:
            raise AuthStoreUnavailableError(
                f"Couldn't open the account database {self.path}: {exc}\n  Check that Hassette's user owns the file and"
                " its folder and that the disk has space, then restart Hassette."
            ) from exc

    async def close(self) -> None:
        """Close the connection once the write in progress, if any, has finished. Safe to call again."""
        async with self.write_lock:
            await close_connection_pair(self, self.CONN_ATTRS, LOGGER)

    def force_close(self) -> None:
        """Synchronously stop the connection, for force-terminal paths that can't await."""
        stop_connection_sync(self.conn)
        self.conn = None

    @contextlib.contextmanager
    def connection(self) -> Iterator[aiosqlite.Connection]:
        """The open connection, turning any failure to use it into ``AuthStoreUnavailableError``.

        A failure to open the file was logged once at startup. A later one is logged here, each time.
        """
        if self.conn is None:
            raise AuthStoreUnavailableError(f"The account database {self.path} isn't open")
        try:
            yield self.conn
        except sqlite3.Error as exc:
            LOGGER.error("Couldn't use the account database %s: %s", self.path, exc, extra={"path": str(self.path)})
            raise AuthStoreUnavailableError(f"Couldn't use the account database {self.path}: {exc}") from exc

    async def fetch_one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | tuple[Any, ...] | None:
        """The first row of a query, or ``None`` when it has none."""
        with self.connection() as conn:
            async with conn.execute(sql, params) as cursor:
                return await cursor.fetchone()

    async def write[T](self, job: Callable[[aiosqlite.Connection], Awaitable[T]]) -> T:
        """Run ``job`` in one transaction, which commits or rolls back even if the caller is cancelled."""

        async def run() -> T:
            async with self.write_lock:
                with self.connection() as conn:
                    await conn.execute("BEGIN IMMEDIATE")
                    try:
                        result = await job(conn)
                        await conn.execute("COMMIT")
                    except BaseException:
                        # SQLite has already rolled back after some failures, a full disk among them.
                        with contextlib.suppress(sqlite3.Error):
                            await conn.execute("ROLLBACK")
                        raise
                    return result

        return await finish_even_if_cancelled(run())

    async def get_account(self) -> Account | None:
        """The account, or ``None`` when nobody has created it."""
        row = await self.fetch_one("SELECT username, password_hash, reset_count FROM account")
        return None if row is None else Account(*row)

    async def create_account(self, username: str, password_hash: str) -> bool:
        """Create the account; ``False``, changing nothing, when there already is one."""

        async def job(conn: aiosqlite.Connection) -> bool:
            cursor = await conn.execute(
                "INSERT INTO account (id, username, password_hash, created_at) VALUES (1, ?, ?, ?) "
                "ON CONFLICT (id) DO NOTHING",
                (username, password_hash, now_seconds()),
            )
            return cursor.rowcount == 1

        return await self.write(job)

    async def change_password(self, old_hash: str, new_hash: str, *, keep: Credential | None) -> bool:
        """Replace the password and end every session but ``keep``. API tokens are untouched.

        Returns:
            ``False``, changing nothing, when the stored hash is no longer ``old_hash``.
        """

        async def job(conn: aiosqlite.Connection) -> bool:
            cursor = await conn.execute(
                "UPDATE account SET password_hash = ? WHERE password_hash = ?", (new_hash, old_hash)
            )
            if cursor.rowcount != 1:
                return False
            kept_id = keep.id if keep is not None and keep.kind == "session" else None
            await conn.execute("DELETE FROM sessions WHERE id IS NOT ?", (kept_id,))
            return True

        return await self.write(job)

    async def reset_password(self, new_hash: str) -> bool:
        """Replace the password without the old one, end every session, and raise ``reset_count``.

        Returns:
            ``False``, changing nothing, when there is no account.
        """

        async def job(conn: aiosqlite.Connection) -> bool:
            cursor = await conn.execute(
                "UPDATE account SET password_hash = ?, reset_count = reset_count + 1", (new_hash,)
            )
            if cursor.rowcount != 1:
                return False
            await conn.execute("DELETE FROM sessions")
            return True

        return await self.write(job)

    async def create_session(self, password_hash: str) -> str | None:
        """Start a session for someone whose password matched ``password_hash``, and clear out expired ones.

        Returns:
            The session id for the cookie, or ``None`` when the password changed since it was checked.
        """
        secret = secrets.token_urlsafe(SECRET_BYTES)

        async def job(conn: aiosqlite.Connection) -> bool:
            now = now_seconds()
            await conn.execute("DELETE FROM sessions WHERE last_used_at <= ?", (now - SESSION_LIFETIME_SECONDS,))
            cursor = await conn.execute(
                "INSERT INTO sessions (secret_hash, created_at, last_used_at) "
                "SELECT ?, ?, ? WHERE EXISTS (SELECT 1 FROM account WHERE password_hash = ?)",
                (hash_secret(secret), now, now, password_hash),
            )
            return cursor.rowcount == 1

        return secret if await self.write(job) else None

    async def find_session(self, secret: str) -> Credential | None:
        """The unexpired session with this id."""
        row = await self.fetch_one(
            "SELECT id FROM sessions WHERE secret_hash = ? AND last_used_at > ?",
            (hash_secret(secret), now_seconds() - SESSION_LIFETIME_SECONDS),
        )
        return None if row is None else Credential("session", row[0])

    async def end_session(self, session: Credential) -> None:
        """Delete a session. One that is already gone is fine."""

        async def job(conn: aiosqlite.Connection) -> None:
            await conn.execute("DELETE FROM sessions WHERE id = ?", (session.id,))

        await self.write(job)

    async def find_token(self, secret: str) -> Credential | None:
        """The API token with this value, an add-on replacement still being announced included."""
        row = await self.fetch_one("SELECT id FROM api_tokens WHERE secret_hash = ?", (hash_secret(secret),))
        return None if row is None else Credential("token", row[0])

    async def still_valid(self, credential: Credential) -> bool:
        """Whether a credential that was accepted earlier hasn't been revoked since."""
        table = CREDENTIAL_TABLES[credential.kind]
        return await self.fetch_one(f"SELECT 1 FROM {table} WHERE id = ?", (credential.id,)) is not None  # noqa: S608

    async def save_last_used(self, credential: Credential) -> bool:
        """Record that a credential was just used, at most once per ``LAST_USED_SAVE_SECONDS``.

        Returns:
            Whether it was saved. ``False`` when the last save is recent, or failed, which is only logged: the caller
            has already been let in.
        """
        table = CREDENTIAL_TABLES[credential.kind]
        now = now_seconds()
        due = f"id = ? AND (last_used_at IS NULL OR last_used_at <= {now - LAST_USED_SAVE_SECONDS})"

        async def job(conn: aiosqlite.Connection) -> bool:
            cursor = await conn.execute(f"UPDATE {table} SET last_used_at = ? WHERE {due}", (now, credential.id))  # noqa: S608
            return cursor.rowcount == 1

        try:
            # Read first, so an ordinary request never waits for the write lock.
            if await self.fetch_one(f"SELECT 1 FROM {table} WHERE {due}", (credential.id,)) is None:  # noqa: S608
                return False
            return await self.write(job)
        except AuthStoreUnavailableError:
            LOGGER.warning("Couldn't save when a %s was last used", credential.kind)
            return False

    async def list_tokens(self) -> list[ApiToken]:
        """Every API token, oldest first, without an add-on replacement that is still being announced."""
        with self.connection() as conn:
            async with conn.execute(
                "SELECT id, name, role = 'addon', created_at, last_used_at FROM api_tokens "
                "WHERE role != 'addon_next' ORDER BY id"
            ) as cursor:
                return [
                    ApiToken(row[0], row[1], is_addon=bool(row[2]), created_at=row[3], last_used_at=row[4])
                    for row in await cursor.fetchall()
                ]

    async def create_token(self, name: str) -> tuple[str, ApiToken]:
        """Create an API token; its value is returned here and never again."""
        secret = generate_api_token()
        now = now_seconds()

        async def job(conn: aiosqlite.Connection) -> int:
            return await insert_token(conn, name, secret, role="user", created_at=now)

        token_id = await self.write(job)
        return secret, ApiToken(token_id, name, is_addon=False, created_at=now, last_used_at=None)

    async def revoke_token(self, token_id: int) -> bool:
        """Delete an API token; ``False`` when there is none with this id."""

        async def job(conn: aiosqlite.Connection) -> bool:
            cursor = await conn.execute("DELETE FROM api_tokens WHERE id = ?", (token_id,))
            return cursor.rowcount == 1

        return await self.write(job)

    async def get_addon_token(self) -> AddonToken | None:
        """The add-on token in use, or ``None`` when hassette hasn't made one."""
        row = await self.fetch_one("SELECT id, addon_secret FROM api_tokens WHERE role = 'addon'")
        return None if row is None else AddonToken(*row)

    async def is_addon_token(self, token: Credential) -> bool:
        """Whether this is the add-on token, or a replacement still being announced."""
        row = await self.fetch_one("SELECT 1 FROM api_tokens WHERE id = ? AND role != 'user'", (token.id,))
        return row is not None

    async def create_addon_token(self, secret: str) -> AddonToken:
        """Store ``secret`` as the add-on token. There must be none yet."""

        async def job(conn: aiosqlite.Connection) -> int:
            return await insert_token(conn, ADDON_TOKEN_NAME, secret, role="addon", created_at=now_seconds())

        return AddonToken(await self.write(job), secret)

    async def begin_addon_replacement(self) -> AddonToken:
        """The add-on token's replacement, which works at once alongside the one in use.

        One left by a replacement that Supervisor never confirmed is used again, since Home Assistant may have it.
        """
        secret = generate_api_token()

        async def job(conn: aiosqlite.Connection) -> AddonToken:
            async with conn.execute("SELECT id, addon_secret FROM api_tokens WHERE role = 'addon_next'") as cursor:
                pending = await cursor.fetchone()
            if pending is not None:
                return AddonToken(*pending)
            token_id = await insert_token(conn, ADDON_TOKEN_NAME, secret, role="addon_next", created_at=now_seconds())
            return AddonToken(token_id, secret)

        return await self.write(job)

    async def finish_addon_replacement(self) -> None:
        """Drop the add-on token in use and put its replacement in its place."""

        async def job(conn: aiosqlite.Connection) -> None:
            await conn.execute("DELETE FROM api_tokens WHERE role = 'addon'")
            await conn.execute("UPDATE api_tokens SET role = 'addon' WHERE role = 'addon_next'")

        await self.write(job)

    async def drop_addon_replacement(self) -> Credential | None:
        """Drop a replacement that Supervisor doesn't have, and return it, or ``None`` when there isn't one."""

        async def job(conn: aiosqlite.Connection) -> Credential | None:
            async with conn.execute("DELETE FROM api_tokens WHERE role = 'addon_next' RETURNING id") as cursor:
                row = await cursor.fetchone()
            return None if row is None else Credential("token", row[0])

        return await self.write(job)


async def read_nothing(conn: aiosqlite.Connection) -> None:
    """``open_owned_file``'s reader for this store, which loads nothing at open."""


async def insert_token(conn: aiosqlite.Connection, name: str, secret: str, *, role: str, created_at: int) -> int:
    """Insert an API token row and return its id. The value itself is stored only for an add-on token."""
    cursor = await conn.execute(
        "INSERT INTO api_tokens (name, secret_hash, role, addon_secret, created_at) VALUES (?, ?, ?, ?, ?)",
        (name, hash_secret(secret), role, None if role == "user" else secret, created_at),
    )
    return typing.cast("int", cursor.lastrowid)


def restrict_to_owner(path: Path) -> None:
    """Create ``path`` if it's missing, and let only its owner read it and its ``-wal`` and ``-shm`` files.

    SQLite gives the sidecar files it creates the main file's mode, and as root, its owner.
    """
    if not path.exists():
        # Never opened when it exists: closing any descriptor on a SQLite file drops this process's locks on it.
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT, OWNER_ONLY_MODE))
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            # `sudo hassette account create` for a service that runs as another user, who owns the folder.
            folder = path.parent.stat()
            os.chown(path, folder.st_uid, folder.st_gid)
    for suffix in ("", "-wal", "-shm"):
        with contextlib.suppress(FileNotFoundError):
            Path(f"{path}{suffix}").chmod(OWNER_ONLY_MODE)


def generate_api_token() -> str:
    """A new API token value."""
    return f"{API_TOKEN_PREFIX}{secrets.token_urlsafe(SECRET_BYTES)}"


def hash_secret(secret: str) -> str:
    """The stored form of a session id or API token. A slow hash adds nothing for a value nobody can guess."""
    return hashlib.sha256(secret.encode()).hexdigest()


def now_seconds() -> int:
    """The current time in whole Unix seconds. Tests patch it."""
    return Instant.now().timestamp()
