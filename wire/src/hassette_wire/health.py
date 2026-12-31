from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from hassette_wire.cli_format import CliFormat
from hassette_wire.config import ConfigReloadError, UnreadFile
from hassette_wire.enums import OpenHassettePart, OpenResourceStatus
from hassette_wire.literals import OpenBootIssueSeverity, OpenLivenessStatus, OpenSystemHealthStatus

API_SCHEMA_VERSION = 8
"""The API schema this server serves, reported as ``SystemStatusResponse.api_schema_version``.

An integer, not a release version, so a build from main reports the API it actually serves. hassette-client
compares it against its ``MIN_API_SCHEMA_VERSION``; see that constant for when to raise this one.
"""


class BootIssue(BaseModel):
    """A problem found while the server started, listed in ``SystemStatusResponse.boot_issues``."""

    severity: OpenBootIssueSeverity
    label: str
    detail: str


class ServiceInfo(BaseModel):
    """One framework service and its lifecycle status, listed in ``SystemStatusResponse.services``."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    name: str
    status: OpenResourceStatus
    ready_phase: str | None = None
    """Human-readable description of the current readiness phase, or None if not available."""
    error: str | None = None
    """The message of the error behind a failed or crashed status; ``None`` in every other status."""
    exception_type: str | None = None
    """That error's exception class name."""
    changed_at: float | None = None
    """When ``status`` last changed (Unix epoch seconds); ``None`` before the first change."""
    part: OpenHassettePart | None = None
    """The part of Hassette the service belongs to; ``None`` from a server released before parts existed."""


class SystemStatusResponse(BaseModel):
    """Overall server health, served by ``GET /api/health``."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    status: OpenSystemHealthStatus
    websocket_connected: bool
    bootstrap_released: bool
    uptime_seconds: Annotated[float, CliFormat("uptime")]
    entity_count: int
    app_count: Annotated[int, CliFormat("instance_count")]
    """Number of app instances currently tracked (starting, running, or failed), not the number of configured apps.

    A configured app that is stopped or disabled, or whose instances haven't been created yet, is not counted, so
    this is ``0`` before app bootstrap and can be lower than the total ``GET /api/apps`` lists."""
    services: Annotated[list[ServiceInfo], CliFormat("services")] = Field(default_factory=list)
    version: str = ""
    api_schema_version: int = 0
    """The server's ``API_SCHEMA_VERSION``; ``0`` from a server released before the schema existed."""
    boot_issues: list[BootIssue] = Field(default_factory=list)
    log_queue_drops: int = 0
    """Log records dropped because the log queue was full — tune ``logging.log_queue_max``."""

    db_write_queue_drops: int = 0
    """Log records dropped because the DB write queue was full, unavailable, or closed."""

    log_persistence_active: bool = False
    """Whether log records are being persisted. When ``False``, a ``db_write_queue_drops`` of 0 does not mean
    logs are being stored."""

    config_reload_error: ConfigReloadError | None = None
    """Set while the last config reload was rejected."""

    unread_files: list[UnreadFile] | None = None
    """Config files and app files with edits that aren't in use, whether or not automatic reloads are on. A reload of
    all or changed apps loads them, unless ``config_reload_error`` still stands; starting or reloading one app
    doesn't. ``None`` when they couldn't be looked up,
    and from a server released before this existed."""

    settings_needing_restart: list[str] = Field(default_factory=list)
    """Settings Hassette has read a new value for but uses only after a restart, by dotted name. ``GET /api/config``
    gives their old and new values in ``pending_restart``."""

    pending_wait_for_count: int = 0
    """``Bus.wait_for`` calls currently awaiting an event, across all apps. A count that keeps growing usually
    means a ``wait_for`` leak (e.g. a retry loop re-arming waits that never resolve)."""


class LivenessResponse(BaseModel):
    """Response model for GET /api/health/live."""

    status: OpenLivenessStatus


class ReadinessResponse(BaseModel):
    """Response model for GET /api/health/ready."""

    status: OpenSystemHealthStatus
    ready: bool
