"""Normalizing raw ``[hassette.apps]`` entries before ``AppManifest`` validates them."""

from logging import getLogger
from pathlib import Path

from hassette.types.types import AppDict, RawAppDict

LOGGER = getLogger(__name__)


def clean_app(app_key: str, app_dict: RawAppDict, app_dir: Path) -> AppDict:
    """Normalize a raw app config entry into an ``AppDict``.

    Adds a ``.py`` extension when the filename has none, defaults ``app_dir`` to the given directory, resolves the
    app file's absolute filesystem path, wraps a single config in a list, and fills defaults for optional fields.

    Args:
        app_key: Key of the app entry in the configuration.
        app_dict: Raw app entry as read from the configuration; ``filename`` and ``app_dir`` are updated in place.
        app_dir: Directory to use when the entry does not set ``app_dir``.

    Returns:
        The normalized app entry.
    """
    filename = Path(app_dict["filename"])

    # handle missing file extensions
    if not filename.suffix:
        LOGGER.debug(
            "Filename %s for app %s has no extension, assuming .py",
            filename.name,
            app_key,
        )
        app_dict["filename"] = filename.with_suffix(".py").as_posix()

    if "app_dir" not in app_dict or not app_dict["app_dir"]:
        LOGGER.debug("Setting app_dir for app %s to %s", filename, app_dir)
        app_dict["app_dir"] = app_dir

    full_path = (Path(app_dict["app_dir"]) / app_dict["filename"]).resolve()

    app_configs = app_dict.get("config", [])
    app_configs = app_configs if isinstance(app_configs, list) else [app_configs]

    clean_app_dict = AppDict(
        app_key=app_key,
        filename=app_dict["filename"],
        class_name=app_dict["class_name"],
        app_dir=Path(app_dict["app_dir"]),
        enabled=app_dict.get("enabled", True),
        autostart=app_dict.get("autostart", True),
        config=app_configs,
        full_path=full_path,
        store_key=app_dict.get("store_key", ""),
        store_shared=app_dict.get("store_shared", False),
    )
    # Omitted when unset so AppManifest's own default (the app key) still applies.
    if display_name := app_dict.get("display_name"):
        clean_app_dict["display_name"] = display_name
    # Copied whenever present, so AppManifest validates (and rejects) whatever the config wrote.
    if "description" in app_dict:
        clean_app_dict["description"] = app_dict["description"]

    return clean_app_dict
