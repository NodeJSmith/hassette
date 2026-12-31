"""Which session or API token opened each live WebSocket connection, so revoking one can close it."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager

from hassette.web.auth.store import Credential, CredentialKind


class LiveConnections:
    """The open ``/ws`` connections that a session or an API token let in.

    A trusted proxy's connections aren't here: nothing stored can revoke them.
    """

    def __init__(self) -> None:
        self.closers: dict[Callable[[], None], Credential] = {}

    @contextmanager
    def track(self, credential: Credential, close: Callable[[], None]) -> Iterator[None]:
        """Track a connection while it's open; ``close`` asks it to close, without waiting."""
        self.closers[close] = credential
        try:
            yield
        finally:
            del self.closers[close]

    def close_credential(self, credential: Credential) -> None:
        """Close every connection this session or token opened."""
        for close, opened_by in list(self.closers.items()):
            if opened_by == credential:
                close()

    def close_kind(self, kind: CredentialKind, *, keep: Credential | None = None) -> None:
        """Close every connection opened by a session, or by an API token, except those ``keep`` opened."""
        for close, opened_by in list(self.closers.items()):
            if opened_by.kind == kind and opened_by != keep:
                close()
