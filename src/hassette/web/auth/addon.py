"""Pairing the add-on with Home Assistant: the token the integration uses, and announcing it to Supervisor.

Supervisor keeps the latest announcement and passes a changed one on to Home Assistant, where the hass-hassette
integration follows it by itself. It stops and asks the user for a token only if its own is rejected before a new one
is announced, so the order here matters: a replacement works before it's announced, and the old token works until
Supervisor has the new one.
"""

import asyncio
import os
import socket
from logging import getLogger
from pathlib import Path

import aiohttp
from hassette_wire import ProblemCode

from hassette.utils.async_utils import finish_even_if_cancelled
from hassette.web.auth.connections import LiveConnections
from hassette.web.auth.store import AddonToken, AuthStore, Credential, generate_api_token
from hassette.web.errors import WebApiError

LOGGER = getLogger(__name__)

SUPERVISOR_URL = "http://supervisor"

LEGACY_TOKEN_FILE = Path("/config/.web_api_token")
"""Where earlier versions of the add-on kept the token, which a paired integration still uses."""

ANNOUNCE_TIMEOUT = aiohttp.ClientTimeout(total=10)


class AnnounceError(Exception):
    """Supervisor didn't confirm an announcement.

    Attributes:
        refused: Whether Supervisor certainly doesn't have it. ``False`` when it may, as after a timeout.
    """

    def __init__(self, message: str, *, refused: bool) -> None:
        super().__init__(message)
        self.refused = refused


class AddonPairing:
    """Holds the add-on token in the auth store and tells Supervisor about it."""

    def __init__(
        self,
        store: AuthStore,
        connections: LiveConnections,
        port: int,
        *,
        supervisor_url: str = SUPERVISOR_URL,
        legacy_token_file: Path | None = None,
    ) -> None:
        self.store = store
        self.connections = connections
        self.port = port
        self.supervisor_url = supervisor_url
        self.legacy_token_file = legacy_token_file or LEGACY_TOKEN_FILE
        self.lock = asyncio.Lock()
        """Held while announcing, so two announcements can't reach Supervisor out of order."""

    async def prepare_token(self) -> None:
        """Make sure there is an add-on token: the one an earlier version kept in a file, else a new one.

        The file is deleted once there is a stored token, whether or not it came from the file.

        Raises:
            AuthStoreUnavailableError: The token couldn't be stored. The file is kept.
        """
        if await self.store.get_addon_token() is None:
            imported = read_token_file(self.legacy_token_file)
            await self.store.create_addon_token(imported or generate_api_token())
            if imported:
                LOGGER.info("Moved the add-on's token from %s into the account database", self.legacy_token_file)
        try:
            self.legacy_token_file.unlink(missing_ok=True)
        except OSError as exc:
            LOGGER.warning("Couldn't delete the old token file %s: %s", self.legacy_token_file, exc)

    async def announce_current(self) -> None:
        """Announce the token in use, once hassette serves. A failure is logged and stops nothing.

        Raises:
            AuthStoreUnavailableError: The token couldn't be read.
        """
        async with self.lock:
            token = await self.store.get_addon_token()
            if token is None:
                return
            try:
                await self.announce(token)
            except AnnounceError as exc:
                LOGGER.warning("Couldn't announce hassette to Home Assistant through Supervisor: %s", exc)
                return
            await self.drop_replacement()
        LOGGER.info(
            "Announced hassette to Home Assistant; the hassette integration can now be set up from its Discovered card"
        )

    async def replace(self) -> None:
        """Give Home Assistant a new token, then drop the old one and close the connections it opened.

        Raises:
            WebApiError: ``addon_announce_failed``; Supervisor didn't accept the new token, and the old one still works.
            AuthStoreUnavailableError: The auth store failed. The old token still works.
        """
        await finish_even_if_cancelled(self.run_replacement())

    async def run_replacement(self) -> None:
        """``replace()``'s work, which runs to completion even if the caller goes away."""
        async with self.lock:
            old = await self.store.get_addon_token()
            new = await self.store.begin_addon_replacement()
            try:
                await self.announce(new)
            except AnnounceError as exc:
                LOGGER.warning("Kept the add-on's token, because Supervisor didn't accept a new one: %s", exc)
                await self.undo_replacement(old, refused=exc.refused)
                raise WebApiError(
                    ProblemCode.ADDON_ANNOUNCE_FAILED,
                    "Home Assistant didn't accept the new token, so the old one still works. Try again later.",
                ) from exc
            await self.store.finish_addon_replacement()
            if old is not None:
                self.connections.close_credential(Credential("token", old.id))
        LOGGER.info("Replaced the add-on's token and announced the new one to Home Assistant")

    async def undo_replacement(self, old: AddonToken | None, *, refused: bool) -> None:
        """Go back to the old token after a replacement that Supervisor didn't confirm.

        When Supervisor may have passed the replacement on, the old token is announced again before the replacement is
        dropped. If that fails too, both keep working until a later announcement gets through.
        """
        if not refused and old is not None:
            try:
                await self.announce(old)
            except AnnounceError as exc:
                LOGGER.warning("Couldn't announce the add-on's old token again; the new one works too for now: %s", exc)
                return
        await self.drop_replacement()

    async def drop_replacement(self) -> None:
        """Drop the replacement and close anything it opened."""
        dropped = await self.store.drop_addon_replacement()
        if dropped is not None:
            self.connections.close_credential(dropped)

    async def announce(self, token: AddonToken) -> None:
        """Tell Supervisor how the integration reaches hassette.

        Raises:
            AnnounceError: Supervisor refused it, or didn't answer.
        """
        payload = {
            "service": "hassette",
            # Supervisor sets the container's hostname to the add-on's, which is how Core reaches it.
            "config": {"host": socket.gethostname(), "port": self.port, "auth_token": token.secret},
        }
        headers = {"Authorization": f"Bearer {os.environ.get('SUPERVISOR_TOKEN', '')}"}
        try:
            async with (
                aiohttp.ClientSession(timeout=ANNOUNCE_TIMEOUT) as session,
                session.post(f"{self.supervisor_url}/discovery", json=payload, headers=headers) as response,
            ):
                if response.ok:
                    return
                body = (await response.text(errors="replace"))[:500]
                status = response.status
        except aiohttp.ClientConnectorError as exc:
            raise AnnounceError(str(exc), refused=True) from exc
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise AnnounceError(str(exc) or type(exc).__name__, refused=False) from exc
        # A 4xx is a refusal. After a 5xx, Supervisor may already have stored it.
        raise AnnounceError(f"HTTP {status}: {body}", refused=status < 500)


def read_token_file(path: Path) -> str | None:
    """The token in ``path``, or ``None`` when the file is missing, blank or unreadable, which is logged."""
    try:
        token = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        LOGGER.warning("Couldn't read the old token file %s, so the add-on gets a new token: %s", path, exc)
        return None
    if not token:
        LOGGER.warning("The old token file %s is empty, so the add-on gets a new token", path)
    return token or None
