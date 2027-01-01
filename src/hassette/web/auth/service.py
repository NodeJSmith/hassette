"""``WebAuth``: signing in, setting up and changing the account, and ending access."""

import secrets
from logging import getLogger

from hassette_wire import ProblemCode
from starlette.datastructures import State

from hassette.exceptions.storage import AuthStoreUnavailableError
from hassette.utils.async_utils import finish_even_if_cancelled
from hassette.web.auth.addon import AddonPairing
from hassette.web.auth.connections import LiveConnections
from hassette.web.auth.passwords import PasswordGate
from hassette.web.auth.store import AuthStore, Credential
from hassette.web.errors import WebApiError

LOGGER = getLogger(__name__)

SETUP_CODE_BYTES = 16
"""Bytes of randomness in the setup code: too many to guess, and short enough to copy by hand."""


class WebAuth:
    """Everything the web API's sign-in needs: the store, and what lives only as long as the process.

    ``WebApiService`` owns it, and ``create_fastapi_app()`` puts it on the app's state for the gate and the routes.

    Ending access saves the change and closes the live connections as one piece of work that finishes even if the
    request is cancelled, because nothing checks an open connection's credential again.
    """

    store: AuthStore

    passwords: PasswordGate

    connections: LiveConnections

    setup_code: str | None
    """The code that creates the account from a browser hassette doesn't trust yet, or ``None`` when none works."""

    addon: AddonPairing | None
    """Set only when hassette runs as the add-on."""

    seen_reset_count: int
    """The account's ``reset_count`` when it was last looked at, so a higher one means a reset since."""

    def __init__(self, store: AuthStore) -> None:
        self.store = store
        self.passwords = PasswordGate()
        self.connections = LiveConnections()
        self.setup_code = None
        self.addon = None
        self.seen_reset_count = 0

    async def account_exists(self) -> bool:
        """Whether someone has created the account."""
        return await self.store.get_account() is not None

    def make_setup_code(self) -> str:
        """Replace the setup code with a new one and return it, for printing."""
        self.setup_code = secrets.token_urlsafe(SETUP_CODE_BYTES)
        return self.setup_code

    async def set_up(self, username: str, password: str, setup_code: str | None, *, trusted: bool) -> str | None:
        """Create the account.

        Args:
            username: The account's username.
            password: Its password.
            setup_code: What the caller typed for the code in the startup log.
            trusted: Whether the caller is in without signing in (see ``is_trusted_caller``), so it needs no code
                and gets no session.

        Returns:
            A session id for the cookie, or ``None`` for a trusted caller.

        Raises:
            WebApiError: ``account_exists`` or ``invalid_setup_code``.
        """
        if await self.account_exists():
            raise account_exists_error()
        if not trusted:
            self.require_setup_code(setup_code)
        password_hash = await self.passwords.hash(password)
        if not await self.store.create_account(username, password_hash):
            raise account_exists_error()
        self.setup_code = None
        LOGGER.info("Created the account for signing in to the web UI")
        return None if trusted else await self.store.create_session(password_hash)

    def require_setup_code(self, setup_code: str | None) -> None:
        """Raise ``invalid_setup_code`` unless ``setup_code`` is the one that was printed."""
        if self.setup_code is None:
            raise WebApiError(
                ProblemCode.INVALID_SETUP_CODE, "No setup code works right now. Restart Hassette to get one in its log."
            )
        # As bytes, because compare_digest() raises on a str holding anything but ASCII.
        if setup_code is None or not secrets.compare_digest(setup_code.strip().encode(), self.setup_code.encode()):
            raise WebApiError(
                ProblemCode.INVALID_SETUP_CODE, "That isn't the setup code from Hassette's most recent start"
            )

    async def sign_in(self, username: str, password: str) -> str:
        """Check a username and password and start a session.

        Returns:
            The session id for the cookie.

        Raises:
            WebApiError: ``invalid_credentials`` or ``sign_in_paused``.
        """
        account = await self.store.get_account()
        password_hash = account.password_hash if account is not None and account.username == username else None
        session = None
        if await self.passwords.check(password, password_hash) and password_hash is not None:
            session = await self.store.create_session(password_hash)
        if session is None:
            raise WebApiError(ProblemCode.INVALID_CREDENTIALS, "Wrong username or password")
        return session

    async def sign_out(self, session: Credential) -> None:
        """End a session and close the connections it opened."""

        async def run() -> None:
            await self.store.end_session(session)
            self.connections.close_credential(session)

        await finish_even_if_cancelled(run())

    async def change_password(
        self, new_password: str, *, current_password: str | None, session: Credential | None, trusted: bool
    ) -> None:
        """Change the password and end every other session. API tokens keep working.

        Args:
            new_password: The new password.
            current_password: What the caller typed for the current one. Ignored when ``trusted``.
            session: The caller's own session, which stays signed in.
            trusted: Whether the caller may skip the current password.

        Raises:
            WebApiError: ``no_account``, ``invalid_credentials`` or ``sign_in_paused``.
        """
        account = await self.store.get_account()
        if account is None:
            raise WebApiError(ProblemCode.NO_ACCOUNT, "There is no account yet")
        wrong_password = WebApiError(ProblemCode.INVALID_CREDENTIALS, "The current password is wrong")
        if not trusted and not await self.passwords.check(current_password or "", account.password_hash):
            raise wrong_password
        new_hash = await self.passwords.hash(new_password)

        async def run() -> bool:
            changed = await self.store.change_password(account.password_hash, new_hash, keep=session)
            if changed:
                self.connections.close_sessions(keep=session)
                LOGGER.info("Changed the account's password")
            return changed

        if not await finish_even_if_cancelled(run()):
            raise wrong_password  # someone else changed it while this one was being checked

    async def revoke_token(self, token: Credential) -> bool:
        """Revoke an API token and close the connections it opened; ``False`` when it doesn't exist."""

        async def run() -> bool:
            revoked = await self.store.revoke_token(token.id)
            if revoked:
                self.connections.close_credential(token)
            return revoked

        return await finish_even_if_cancelled(run())

    async def notice_password_reset(self) -> None:
        """Act on a password reset from the command line since the last call.

        The command has already ended every session in the file. This closes the connections they had open and forgets
        the wrong guesses, which only this process knows about.
        """
        account = await self.store.get_account()
        reset_count = 0 if account is None else account.reset_count
        if reset_count == self.seen_reset_count:
            return
        self.seen_reset_count = reset_count
        self.connections.close_sessions()
        self.passwords.clear_wrong_guesses()
        LOGGER.info("The password was reset from the command line; every browser is signed out")


def account_exists_error() -> WebApiError:
    """The error for creating an account when there already is one."""
    return WebApiError(ProblemCode.ACCOUNT_EXISTS, "This server already has an account. Log in instead.")


def get_web_auth(state: State) -> WebAuth:
    """The app's ``WebAuth``.

    Raises:
        AuthStoreUnavailableError: The app was built without one.
    """
    auth: WebAuth | None = getattr(state, "auth", None)
    if auth is None:
        raise AuthStoreUnavailableError("This app was built without an account database")
    return auth
