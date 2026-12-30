from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from hassette_wire.literals import OpenSettingSourceKind


class SettingSource(BaseModel):
    """Where one setting's value comes from."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    kind: OpenSettingSourceKind
    name: str | None = None
    """The file's path (``config_file``, ``env_file``), the variable's name (``env_var``) or the flag (``cli_flag``).
    ``None`` for the other kinds."""


class PendingRestartSetting(BaseModel):
    """A setting that changed on disk and takes effect only when Hassette restarts."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    key: str
    """The setting's dotted name, such as ``logging.log_level``."""
    old_value: Any = None
    """The value Hassette is running with. ``None`` for a secret."""
    new_value: Any = None
    """The value a restart would use. ``None`` for a secret."""
    secret: bool = False
    """Whether the setting is a secret, whose values are never served."""
    changed_at: float
    """When the change was saved, in epoch seconds. When no saved file carries it, such as a removed override,
    when Hassette read it."""
    source: SettingSource
    """Where the new value comes from; ``default`` when the setting was removed."""


class ConfigReloadError(BaseModel):
    """The last config reload was rejected, so Hassette is running the config it had before."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    message: str
    """What is wrong. A secret is never repeated; another rejected value, such as a time zone, can be quoted."""
    rejected_at: float
    """When the reload was rejected, in epoch seconds."""
    file: str | None = None
    """The path of the file the mistake is most likely in: the one the error names, else the last one saved since
    Hassette read its config. ``None`` when no file changed."""
    file_saved_at: float | None = None
    """When ``file`` was saved, in epoch seconds."""


class UnreadFile(BaseModel):
    """A config file that changed after Hassette last read its settings."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    file: str
    """The file's path."""
    saved_at: float | None = None
    """When it was saved, in epoch seconds. ``None`` when it was deleted."""


class ConfigSchemaResponse(BaseModel):
    """Complete Hassette configuration as a JSON schema plus current values.

    ``config_schema`` is the fully-inlined JSON schema (all ``$ref``/``$defs`` resolved)
    derived from ``HassetteConfig.model_json_schema()``.  ``config_values`` is the current
    configuration serialized to JSON with ``SecretStr`` fields replaced by a masked
    placeholder.  Every field and nested group is present — nothing is omitted.
    ``config_defaults`` mirrors the shape of ``config_values`` and holds each field's schema
    default; a field with no schema default (including ``default_factory`` fields) is omitted.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    config_schema: dict[str, Any]
    config_values: dict[str, Any]
    config_defaults: dict[str, Any] = Field(default_factory=dict)
    pending_restart: list[PendingRestartSetting] = Field(default_factory=list)
    """Settings that changed on disk since Hassette started and need a restart. ``config_values`` still holds the
    running values."""
    reload_error: ConfigReloadError | None = None
    """Set while the last reload was rejected."""
    config_sources: dict[str, SettingSource] = Field(default_factory=dict)
    """Where each setting's value in ``config_values`` came from, keyed by dotted name (``logging.log_level``).
    A setting nothing sets has the kind ``default``. App entries under ``apps`` are not listed."""
    last_read_at: float | None = None
    """When Hassette last read its config successfully, in epoch seconds."""
    unread_files: list[UnreadFile] = Field(default_factory=list)
    """Config files saved, added or deleted since then, whether or not automatic reloads are on."""
