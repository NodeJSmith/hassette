"""Preparing an app module file for import: its canonical name, ``sys.path`` and stale bytecode.

The import itself happens in ``hassette.app.loader``.
"""

import importlib.machinery
import importlib.util
import os
import sys
from collections.abc import Collection
from logging import getLogger
from pathlib import Path

LOGGER = getLogger(__name__)
ADDED_TO_SYS_PATH: set[str] = set()
"""The ``sys.path`` entries ``ensure_on_sys_path`` added. One that was already there belongs to the user."""


def remove_cached_bytecode(module_path: Path) -> None:
    """Delete the module's ``__pycache__`` file so the next import compiles the current source.

    The source loader trusts a ``.pyc`` whose recorded mtime (whole seconds) and size match the file, so a
    same-size edit saved within a second of the last compile would otherwise import the old code. A module imported
    through a link has its file beside the link, so both places are cleared.
    """
    # Not `resolve()`, which raises for a link that leads back to itself.
    for path in {module_path, Path(os.path.realpath(module_path))}:
        pyc = Path(importlib.util.cache_from_source(str(path)))
        try:
            pyc.unlink(missing_ok=True)
        except OSError as exc:
            LOGGER.warning(
                "Could not remove cached bytecode %s before re-importing %s; the import may use stale bytecode: %s",
                pyc,
                module_path,
                exc,
            )


def ensure_namespace_package(root: Path, pkg_name: str) -> None:
    """Ensure a namespace package rooted at `root` is importable as `pkg_name`.

    Args:
        root: Directory to treat as the root of the namespace package.
        pkg_name: The package name to use (e.g. 'apps')

    Behavior:
    ---------
    - Creates/updates sys.modules[pkg_name] as a namespace package.
    - Adds `root` to submodule_search_locations so 'pkg_name.*' resolves under this directory.
    """
    root = root.resolve()
    if pkg_name in sys.modules and hasattr(sys.modules[pkg_name], "__path__"):
        ns_pkg = sys.modules[pkg_name]
        # extend search locations if necessary
        if str(root) not in ns_pkg.__path__:
            ns_pkg.__path__.append(str(root))
        return

    # Synthesize a namespace package
    spec = importlib.machinery.ModuleSpec(pkg_name, loader=None, is_package=True)
    ns_pkg = importlib.util.module_from_spec(spec)
    ns_pkg.__path__ = [str(root)]
    sys.modules[pkg_name] = ns_pkg


def module_name_for(app_dir: Path, full_path: Path, pkg_name: str) -> str:
    """Map a file within app_dir to a stable module name under the 'apps' package.

    Args:
        app_dir: The root directory containing apps (e.g. /path/to/apps)
        full_path: The full path to the app module file (e.g. /path/to/apps/my_app.py)
        pkg_name: The package name to use (e.g. 'apps')

    Returns:
        The dotted module name (e.g. 'apps.my_app')

    Examples:
      app_dir=/path/to/apps
        /path/to/apps/my_app.py         -> apps.my_app
        /path/to/apps/notifications/email_digest.py -> apps.notifications.email_digest
    """
    if not full_path.exists():
        raise FileNotFoundError(f"Module path does not exist: {full_path}")

    if full_path.is_dir():
        raise IsADirectoryError(f"Module path is a directory, expected a file: {full_path}")

    app_dir = app_dir.resolve()
    full_path = full_path.resolve()

    rel = full_path.relative_to(app_dir).with_suffix("")  # drop .py
    parts = list(rel.parts)
    if not pkg_name:
        return ".".join(parts)
    return ".".join([pkg_name, *parts])


def ensure_on_sys_path(dir_path: Path) -> None:
    """Ensure the given path is on sys.path for module resolution.

    Args:
        dir_path: Directory to add to sys.path

    Note:
      - Will not add root directories (with <=1 parts) for safety.
    """
    dir_path = dir_path.resolve()
    if len(dir_path.parts) <= 1:
        LOGGER.warning("Refusing to add root directory %s to sys.path", dir_path)
        return

    if str(dir_path) not in sys.path:
        sys.path.insert(0, str(dir_path))
        ADDED_TO_SYS_PATH.add(str(dir_path))


def drop_from_sys_path(unless_in: Collection[Path]) -> None:
    """Remove every directory ``ensure_on_sys_path`` added, except those in ``unless_in``."""
    dropped = ADDED_TO_SYS_PATH - {str(directory) for directory in unless_in}
    sys.path[:] = [entry for entry in sys.path if entry not in dropped]
    ADDED_TO_SYS_PATH.difference_update(dropped)
