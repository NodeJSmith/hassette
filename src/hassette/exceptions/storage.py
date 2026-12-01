"""Errors raised by Hassette's on-disk stores: the telemetry database and app caches."""

from pathlib import Path
from typing import Literal

from hassette.exceptions.base import HassetteError

StoreRefusalReason = Literal["corrupt", "too_new"]
"""Why a cache file was refused: SQLite reports it damaged, or its ``user_version`` is newer than the code."""

REFUSAL_SUGGESTIONS: dict[StoreRefusalReason, str] = {
    "corrupt": (
        "Hassette left the file in place. To fix it by hand, stop Hassette, then restore the file from a backup,"
        " or delete it to start this app's cache empty."
    ),
    "too_new": (
        "Hassette left the file in place. Upgrade Hassette to a version that reads it. Otherwise, stop Hassette,"
        " then restore an older copy from a backup, or delete the file to start this app's cache empty."
    ),
}
"""The ``suggestion`` each refusal reason carries."""


class TelemetryUnavailableError(HassetteError):
    """The telemetry store could not satisfy a read (down, slow, or closed)."""


class SchemaVersionError(HassetteError):
    """Raised when the on-disk database schema version is ahead of the code's expected head.

    This indicates the database was created by a newer binary, so the service must not auto-delete
    it; manual intervention is required. ``DatabaseService`` is a required service, so this ends the
    process like any other of its failures.
    """


class StoreRefusedError(HassetteError):
    """Hassette refused to open an app's cache file because it is corrupt or was written by a newer Hassette.

    The file stays where it is. Hassette never deletes, moves or recreates it, and writes no schema or data to it.
    Every app instance that uses the file fails to start, with this error as its reason.

    Attributes:
        path: The refused database file.
        reason: ``"corrupt"`` when SQLite reports the file as damaged or not a database, ``"too_new"`` when its
            ``user_version`` is higher than this version of Hassette reads.
        found: The file's ``user_version`` when ``reason`` is ``"too_new"``, otherwise ``None``.
        supported: The highest ``user_version`` this version of Hassette reads when ``reason`` is ``"too_new"``,
            otherwise ``None``.
    """

    def __init__(
        self, path: Path, reason: StoreRefusalReason, *, found: int | None = None, supported: int | None = None
    ) -> None:
        problem = (
            f"written by a newer Hassette (schema version {found}; this version reads up to {supported})"
            if reason == "too_new"
            else "the file is corrupt or not a SQLite database"
        )
        super().__init__(f"Refused to open cache database {path}: {problem}")
        self.path = path
        self.reason: StoreRefusalReason = reason
        self.found = found
        self.supported = supported
        self.suggestion = REFUSAL_SUGGESTIONS[reason]
