import json
import os
import sys
from collections.abc import Iterable
from contextlib import suppress
from logging import getLogger
from pathlib import Path
from typing import cast, get_args

from hassette_wire import LogLevel

from hassette import context
from hassette.config.locations import ENV_NESTED_DELIMITER, SETTINGS_ENV_PREFIX, env_lookup
from hassette.exceptions import HassetteNotInitializedError

LOG_LEVEL_VALUES = get_args(LogLevel)
DEFAULT_LOG_LEVEL: LogLevel = "INFO"

LOGGER = getLogger(__name__)


def get_dev_mode() -> bool:
    """Check if developer mode should be enabled.

    Returns:
        True if developer mode is enabled, False otherwise.
    """
    with suppress(HassetteNotInitializedError):
        curr_config = context.get_hassette_config()
        return curr_config.dev_mode

    enabled = False
    reason = None

    if "debugpy" in sys.modules:
        enabled = True
        reason = "debugpy"
    elif sys.gettrace() is not None:
        enabled = True
        reason = "sys.gettrace()"
    elif sys.flags.dev_mode:
        enabled = True
        reason = "python -X dev"

    if enabled:
        LOGGER.setLevel(get_log_level())
        LOGGER.info("Developer mode enabled (%s)", reason)

    return enabled


def is_addon_runtime() -> bool:
    """Whether hassette runs as the Home Assistant add-on.

    ``docker/addon/run.sh`` exports ``HASSETTE_DOCKER_RUNTIME=addon``. ``SUPERVISOR_TOKEN`` is not
    used because other Supervisor-managed containers also have it.
    """
    return os.environ.get("HASSETTE_DOCKER_RUNTIME") == "addon"


def filter_paths_to_unique_existing(paths: Iterable[Path]) -> set[Path]:
    """Resolve the provided paths and keep only the unique ones that exist.

    Args:
        paths: The paths to resolve and filter.

    Returns:
        The resolved paths that exist. Missing paths are dropped silently.
    """
    resolved = {p.resolve() for p in paths}
    return {p for p in resolved if p.exists()}


def get_log_level() -> LogLevel:
    """Return the bootstrap log level, used before the config is loaded.

    Reads ``HASSETTE__LOGGING__LOG_LEVEL``, the same variable that sets ``logging.log_level``, matching its
    name case-insensitively as the settings env source does.
    """
    log_level = env_lookup(os.environ, f"{SETTINGS_ENV_PREFIX}logging{ENV_NESTED_DELIMITER}log_level")
    return coerce_log_level(log_level, DEFAULT_LOG_LEVEL)


def coerce_log_level(value: str | LogLevel | None, fallback: LogLevel) -> LogLevel:
    """Coerce a log level value to a LogLevel string.

    Args:
        value: The log level value to coerce.
        fallback: The fallback log level to use if the input is invalid.

    Returns:
        The coerced log level as a LogLevel string or the fallback value.
    """
    if value is None:
        return fallback

    if not isinstance(value, str):
        LOGGER.warning("Log level %r is not valid, defaulting to %r", str(value), fallback)
        return fallback

    value = value.upper()

    if value not in LOG_LEVEL_VALUES:
        LOGGER.warning("Log level %r is not valid, defaulting to %r", value, fallback)
        return fallback

    return cast("LogLevel", value)


def log_level_default_factory(data: dict[str, LogLevel | None]) -> LogLevel:
    """Default factory for log level fields.

    Returns the model's own ``log_level`` field (e.g. ``LoggingConfig.log_level`` for its per-service
    fields) from the already-validated data dictionary if present, otherwise falls back to ``DEFAULT_LOG_LEVEL``.

    Args:
        data: Dictionary containing field values during model initialization.

    Returns:
        The determined log level.
    """
    return coerce_log_level(data.get("log_level"), DEFAULT_LOG_LEVEL)


def is_json_object(value: str | None) -> bool:
    """Return whether `value` parses as JSON to an object (dict); empty or invalid JSON returns False."""
    if not value:
        return False
    try:
        return isinstance(json.loads(value), dict)
    except ValueError:
        return False
