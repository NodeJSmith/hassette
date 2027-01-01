"""Errors raised by Hassette's on-disk stores: the database, app stores, and the entity state and account databases."""

from pathlib import Path
from typing import Literal

from hassette.exceptions.base import HassetteError

StoreRefusalReason = Literal["corrupt", "too_new"]
"""Why a store was refused: SQLite reports it damaged, or its ``user_version`` is newer than the code."""

StoreKind = Literal["store", "entity_state", "auth"]
"""Which on-disk store was refused: an app's ``store.db``, ``hassette-state.db``, where app-declared entities keep
their values, or ``hassette-auth.db``, which holds the account, its sessions and the API tokens."""

STORE_LABELS: dict[StoreKind, str] = {
    "store": "app store database",
    "entity_state": "entity state database",
    "auth": "account database",
}
"""How a refusal message names each kind of store."""

ADDON_SNAPSHOT_NOTE = (
    " In the Home Assistant add-on, the next start restores the {snapshot} beside it, the last backup's copy, which"
    " can be refused too if that backup ran after the problem began; delete that too to start empty."
)
"""The sentence a whole-file refusal suggestion ends with. Deleting only the live files rolls back to the last
backup's snapshot, which a newer Hassette may also have written, and deleting the snapshot too starts empty. Each use
fills in the snapshot's name as a literal, because this package can't import ``hassette.core``; a test pins the names
against ``snapshot_path_for``."""

REFUSAL_SUGGESTIONS: dict[tuple[StoreKind, StoreRefusalReason], str] = {
    ("store", "corrupt"): (
        "Hassette left the file in place. To fix it by hand, stop Hassette, then restore the file from a backup,"
        " or delete it with its -wal and -shm files to start this app's store empty."
        + ADDON_SNAPSHOT_NOTE.format(snapshot="store.snapshot.db")
    ),
    ("store", "too_new"): (
        "Hassette left the file in place. Upgrade Hassette to a version that reads it. Otherwise, stop Hassette,"
        " then restore an older copy from a backup, or delete the file with its -wal and -shm files to start this"
        " app's store empty." + ADDON_SNAPSHOT_NOTE.format(snapshot="store.snapshot.db")
    ),
    ("entity_state", "corrupt"): (
        "Hassette left the file in place. To fix it by hand, stop Hassette, then restore the file from a backup, or"
        " delete it with its -wal and -shm files, which resets the value of every switch and sensor apps declare."
        + ADDON_SNAPSHOT_NOTE.format(snapshot="hassette-state.snapshot.db")
    ),
    ("entity_state", "too_new"): (
        "Hassette left the file in place. Upgrade Hassette to a version that reads it. Otherwise, stop Hassette, then"
        " restore an older copy from a backup, or delete it with its -wal and -shm files, which resets the value of"
        " every switch and sensor apps declare." + ADDON_SNAPSHOT_NOTE.format(snapshot="hassette-state.snapshot.db")
    ),
    ("auth", "corrupt"): (
        "Hassette left the file in place. To fix it by hand, stop Hassette, then restore the file from a backup, or"
        " delete it with its -wal and -shm files, which removes the account and every API token, so you set Hassette"
        " up again." + ADDON_SNAPSHOT_NOTE.format(snapshot="hassette-auth.snapshot.db")
    ),
    ("auth", "too_new"): (
        "Hassette left the file in place. Upgrade Hassette to a version that reads it. Otherwise, stop Hassette, then"
        " restore an older copy from a backup, or delete it with its -wal and -shm files, which removes the account"
        " and every API token, so you set Hassette up again."
        + ADDON_SNAPSHOT_NOTE.format(snapshot="hassette-auth.snapshot.db")
    ),
}
"""The ``suggestion`` a whole-file refusal carries, by store and reason."""

INSTANCE_REFUSAL_SUGGESTION = (
    "Hassette left the stored entities in place. To reset this instance's switch and sensor values, stop Hassette and"
    " delete its stored document; the troubleshooting guide's entry on a refused entity state database shows how."
)
"""The ``suggestion`` a one-instance refusal carries (an entity state document that doesn't parse)."""


class DatabaseUnavailableError(HassetteError):
    """The database could not satisfy a read (down, slow, or closed)."""


class InvalidLogCursorError(HassetteError):
    """A log page cursor that this server didn't issue for the requested sort."""


class InvalidTimelineCursorError(HassetteError):
    """A timeline cursor this server didn't issue."""


class WriteQueueUnavailableError(HassetteError):
    """Raised by ``DatabaseService.submit()``/``enqueue()`` when the write queue is gone.

    The distinct type lets callers catch exactly this rejection without also swallowing an unrelated ``RuntimeError``
    — e.g. ``update_heartbeat()`` counts it as a heartbeat failure while a ``RuntimeError`` raised from inside the
    submitted coroutine (such as ``Hassette.session_id`` racing a session teardown) still propagates.
    """


class AuthStoreUnavailableError(HassetteError):
    """``hassette-auth.db`` couldn't be opened, read or written, so nothing in it can let a caller in."""


class StoreRefusedError(HassetteError):
    """Hassette refused a store because it is corrupt or was written by a newer Hassette.

    The store is an app's store file, ``hassette-state.db`` as a whole, one app instance's stored entities inside
    ``hassette-state.db``, or ``hassette-auth.db``. Hassette never deletes, moves or recreates the refused data, and
    writes nothing to it. Every app instance that uses a refused store fails to start, with this error as its reason.
    A refused ``hassette-auth.db`` stops no app; it only refuses every sign-in, session and API token.

    Attributes:
        path: The refused database file.
        reason: ``"corrupt"`` when SQLite reports the file as damaged or not a database, or an instance's stored
            entities don't parse; ``"too_new"`` when the file's ``user_version`` is higher than this version of
            Hassette reads.
        store: Which kind of store was refused.
        instance: The ``(app_key, instance_name)`` whose stored entities were refused, or ``None`` when the whole
            file was.
        found: The file's ``user_version`` when ``reason`` is ``"too_new"``, otherwise ``None``.
        supported: The highest ``user_version`` this version of Hassette reads when ``reason`` is ``"too_new"``,
            otherwise ``None``.
    """

    def __init__(
        self,
        path: Path,
        reason: StoreRefusalReason,
        *,
        store: StoreKind = "store",
        instance: tuple[str, str] | None = None,
        found: int | None = None,
        supported: int | None = None,
    ) -> None:
        if instance is None:
            problem = (
                f"written by a newer Hassette (schema version {found}; this version reads up to {supported})"
                if reason == "too_new"
                else "the file is corrupt or not a SQLite database"
            )
            message = f"Refused to open {STORE_LABELS[store]} {path}: {problem}"
            suggestion = REFUSAL_SUGGESTIONS[(store, reason)]
        else:
            app_key, instance_name = instance
            message = (
                f"Refused the stored entities of app instance '{app_key}/{instance_name}' in {path}:"
                " its stored document doesn't parse"
            )
            suggestion = INSTANCE_REFUSAL_SUGGESTION
        super().__init__(message)
        self.path = path
        self.reason: StoreRefusalReason = reason
        self.store: StoreKind = store
        self.instance = instance
        self.found = found
        self.supported = supported
        self.suggestion = suggestion
