"""The ``[hassette.database]`` settings."""

from pathlib import Path

from hassette_wire import HassettePart
from pydantic import BaseModel, Field, model_validator

from hassette.config.classes import ExcludeExtrasMixin
from hassette.config.setting_ui import setting_ui


class DatabaseConfig(ExcludeExtrasMixin, BaseModel):
    """Database storage, retention, write-queue, and operational-interval settings."""

    path: Path | None = Field(
        default=None, json_schema_extra=setting_ui(HassettePart.HISTORY, "Database file", unset="In the data folder")
    )
    """The SQLite file where Hassette keeps run history and logs.

    Absolute, or relative to the config file that sets it. Defaults to data_dir / "hassette.db" when None.
    """

    retention_days: int = Field(
        default=30, ge=1, json_schema_extra=setting_ui(HassettePart.HISTORY, "Keep history for", unit="days")
    )
    """How long the runs and calls of your apps are kept.

    Framework-tier records use ``framework_retention_days`` instead.
    """

    framework_retention_days: int = Field(
        default=30,
        ge=1,
        json_schema_extra=setting_ui(HassettePart.HISTORY, "Keep Hassette's own history for", unit="days"),
    )
    """How long the runs of Hassette's internal handlers and jobs are kept.

    Must be <= retention_days.
    """

    max_size_mb: float = Field(
        default=500, ge=0, json_schema_extra=setting_ui(HassettePart.HISTORY, "History size limit", unit="MB")
    )
    """The most data the database holds before the oldest records are deleted.

    The limit applies to in-use database pages, not the file on disk: free pages and the WAL don't count, so the
    file can sit above the limit by that amount until reclaim runs. When live data exceeds it, the oldest
    persisted DEBUG log lines are deleted first, then near misses, Hassette's own runs, blocking events, and app runs
    with the calls they made; log lines at INFO and above are exempt and expire only on
    ``logging.log_retention_days``. 0 disables the size failsafe.
    """

    migration_timeout_seconds: int = Field(
        default=120,
        ge=10,
        json_schema_extra=setting_ui(HassettePart.HISTORY, "Database upgrade time limit", unit="seconds"),
    )
    """How long Hassette waits at startup for the database to be upgraded to a new version.

    The database startup phase waits this long on top of ``lifecycle.startup_timeout_seconds``.
    """

    write_queue_max: int = Field(
        default=2000, ge=1, json_schema_extra=setting_ui(HassettePart.HISTORY, "Database write queue")
    )
    """How many database writes can wait their turn before optional ones are dropped.

    Fire-and-forget writes are dropped while a queue is at capacity; awaited and never-drop writes join past it.
    """

    execution_queue_max: int = Field(
        default=1000, ge=1, json_schema_extra=setting_ui(HassettePart.HISTORY, "Run record queue")
    )
    """How many run records can wait to be saved before new ones are dropped.

    It doesn't limit how many handlers and jobs run.
    """

    heartbeat_interval_seconds: int = Field(
        default=30, ge=10, json_schema_extra=setting_ui(HassettePart.HISTORY, "Database check interval", unit="seconds")
    )
    """How often Hassette checks that the database still works.

    A failed check counts toward ``max_consecutive_heartbeat_failures`` only when no database write completed
    since the previous check.
    """

    retention_interval_seconds: int = Field(
        default=3600,
        ge=60,
        json_schema_extra=setting_ui(HassettePart.HISTORY, "Old record cleanup interval", unit="seconds"),
    )
    """How often records past their keep time are deleted."""

    size_failsafe_interval_seconds: int = Field(
        default=3600,
        ge=60,
        json_schema_extra=setting_ui(HassettePart.HISTORY, "Size limit check interval", unit="seconds"),
    )
    """How often Hassette checks the database against its size limit."""

    size_failsafe_max_iterations: int = Field(
        default=10, ge=1, json_schema_extra=setting_ui(HassettePart.HISTORY, "Size cleanup rounds")
    )
    """The most rounds of deleting one size limit check runs."""

    size_failsafe_delete_batch: int = Field(
        default=1000, ge=1, json_schema_extra=setting_ui(HassettePart.HISTORY, "Size cleanup batch")
    )
    """How many records each round of size limit cleanup deletes."""

    retention_delete_batch: int = Field(
        default=1000, ge=1, json_schema_extra=setting_ui(HassettePart.HISTORY, "Old record cleanup batch")
    )
    """How many records past their keep time are deleted at once.

    Each batch commits independently so no single transaction holds a lock across an entire target's delete.
    """

    retention_max_batches_per_target: int = Field(
        default=100, ge=1, json_schema_extra=setting_ui(HassettePart.HISTORY, "Old record cleanup rounds")
    )
    """The most batches of each kind of record one cleanup deletes, leaving the rest for the next one.

    Bounds worst-case occupancy of the write queue when a target has a large backlog; any remainder is picked up
    on the next retention cycle.
    """

    write_submit_timeout_seconds: float = Field(
        default=60.0,
        ge=0.1,
        json_schema_extra=setting_ui(HassettePart.HISTORY, "Database write wait limit", unit="seconds"),
    )
    """How long a database write that something is waiting on can sit in the queue before it gives up.

    On expiry the write is withdrawn and the caller gets a TimeoutError, so a long-running retention or size-
    failsafe pass delays other writers instead of suspending them indefinitely. A write that has already started
    is not interrupted.
    """

    max_consecutive_heartbeat_failures: int = Field(
        default=3, ge=1, json_schema_extra=setting_ui(HassettePart.HISTORY, "Failed database checks allowed")
    )
    """How many database checks in a row can fail before Hassette treats the database as broken."""

    read_timeout_seconds: float = Field(
        default=10.0,
        ge=0.1,
        json_schema_extra=setting_ui(HassettePart.HISTORY, "Database read time limit", unit="seconds"),
    )
    """How long a query of the history can take before it gives up."""

    max_flush_interval_seconds: float = Field(
        default=5.0,
        ge=0.1,
        json_schema_extra=setting_ui(HassettePart.HISTORY, "Longest wait to save a record", unit="seconds"),
    )
    """The longest a run record waits before it's written to the database."""

    framework_record_errors: bool = Field(
        default=True, json_schema_extra=setting_ui(HassettePart.HISTORY, "Always keep Hassette's failures")
    )
    """Whether every failed run of Hassette's internal handlers and jobs is saved.

    When False, framework errors are subject to the same sampling as routine successes — almost never desirable.
    """

    framework_record_slow_ms: float | None = Field(
        default=100.0,
        ge=0,
        json_schema_extra=setting_ui(HassettePart.HISTORY, "Keep Hassette's slow runs over", unit="ms", unset="Off"),
    )
    """A run of an internal handler or job that takes longer than this is saved.

    None disables duration-based persistence.
    """

    framework_record_sample_rate: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        json_schema_extra=setting_ui(HassettePart.HISTORY, "Share of Hassette's routine runs kept"),
    )
    """The fraction, from 0 to 1, of quick and successful internal runs that are saved.

    0.0 drops all routine framework executions; 1.0 persists all (no filtering). Values between 0 and 1 sample
    randomly at the given rate.
    """

    @model_validator(mode="after")
    def validate_framework_retention_days(self) -> "DatabaseConfig":
        """Ensure framework_retention_days stays within the standard retention window."""
        if self.framework_retention_days > self.retention_days:
            raise ValueError(
                f"framework_retention_days ({self.framework_retention_days}) must be <= "
                f"retention_days ({self.retention_days})"
            )
        return self
