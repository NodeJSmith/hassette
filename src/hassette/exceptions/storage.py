"""Errors raised by Hassette's on-disk telemetry database."""

from hassette.exceptions.base import HassetteError


class TelemetryUnavailableError(HassetteError):
    """The telemetry store could not satisfy a read (down, slow, or closed)."""


class SchemaVersionError(HassetteError):
    """Raised when the on-disk database schema version is ahead of the code's expected head.

    This indicates the database was created by a newer binary, so the service must not auto-delete
    it; manual intervention is required. ``DatabaseService`` is a required service, so this ends the
    process like any other of its failures.
    """
