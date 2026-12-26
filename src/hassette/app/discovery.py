"""Finding app classes nobody configured, and the startup warnings about the apps directory.

Hints only: Hassette loads the apps the config names, whatever this module finds.
"""

import ast
import os
import re
import typing
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from logging import getLogger
from pathlib import Path

from pydantic.alias_generators import to_snake

from hassette.config.classes import INSTANCE_NAME_MAX_LENGTH
from hassette.schemas.app_config_shape import configured_instance_names

if typing.TYPE_CHECKING:
    from hassette.config.models import AppsConfig

LOGGER = getLogger(__name__)
# Characters kept free under the instance-name length cap for a suggested key's ``_N`` suffix.
SUGGESTED_KEY_SUFFIX_ROOM = 8
APP_BASE_NAMES = frozenset({"App", "AppSync"})
APP_SCAN_EXCLUDE_DIRS = frozenset(
    {".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".git", "node_modules", "site-packages"}
)
"""Directory names the unconfigured-app scan never descends into, matched against absolute path parts."""


@dataclass
class AppScan:
    """What the unconfigured-app scan found under an apps directory."""

    unconfigured: list[tuple[Path, str]] = field(default_factory=list)
    """``(file path, class name)`` for each app class no app entry configures."""

    unreadable: list[tuple[Path, str]] = field(default_factory=list)
    """``(file path, error message)`` for each ``.py`` file the scan skipped because reading, parsing, or
    resolving it failed, or because it links to a file outside the apps directory."""


def find_unconfigured_app_classes(app_dir: Path, configured: set[tuple[Path, str]]) -> AppScan:
    """Find app classes under `app_dir` that no app entry configures, without importing anything.

    Each ``.py`` file is parsed, not imported, so unconfigured files run no code. A class counts when it
    is defined at module top level and one of its bases, with any subscript stripped (``App[MyConfig]``),
    is the name ``App`` or ``AppSync`` or an attribute ending in one (``hassette.App``). Import aliases and
    indirect subclasses aren't resolved: the result is a newcomer hint, not a completeness check.

    Never raises: an unreadable directory is skipped, and a file that fails to read, parse, or resolve is
    skipped, logged at DEBUG, and reported in ``unreadable``, as is a symlink whose target is outside `app_dir`
    (no app entry could load it). Directories named in ``APP_SCAN_EXCLUDE_DIRS`` are never entered, and an
    `app_dir` whose own absolute path contains one of those names isn't scanned.

    Args:
        app_dir: The apps directory to scan.
        configured: ``(resolved file path, class name)`` pairs already configured by an app entry.

    Returns:
        The unconfigured classes and unreadable files, both in walk order: each directory's files sorted by
        name, then its subdirectories sorted by name, and classes in file order. Paths start with the
        resolved `app_dir` but aren't resolved themselves, so a warning can name them relative to `app_dir`.
    """
    root = app_dir.resolve()
    if not root.is_dir() or APP_SCAN_EXCLUDE_DIRS.intersection(root.parts):
        return AppScan()

    unconfigured: list[tuple[Path, str]] = []
    unreadable: list[tuple[Path, str]] = []
    # os.walk skips directories it can't read instead of raising
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in APP_SCAN_EXCLUDE_DIRS)
        for filename in sorted(f for f in filenames if f.endswith(".py")):
            path = Path(dirpath, filename)
            try:
                class_names = app_class_names(ast.parse(path.read_bytes(), filename=str(path)))
                # manifests hold resolved paths, so a symlinked file matches its configured target
                resolved = path.resolve()
            except Exception as exc:
                LOGGER.debug("Skipping %s in the unconfigured-app scan: %s", path, exc)
                # SyntaxError's str() repeats the file name the warning already shows
                error = f"{exc.msg} (line {exc.lineno})" if isinstance(exc, SyntaxError) else str(exc)
                unreadable.append((path, error))
                continue
            # an app entry can't name a file outside the apps directory, so a snippet for it couldn't load
            if not resolved.is_relative_to(root):
                error = f"links to {resolved}, outside the apps directory"
                LOGGER.debug("Skipping %s in the unconfigured-app scan: %s", path, error)
                unreadable.append((path, error))
                continue
            unconfigured.extend((path, name) for name in class_names if (resolved, name) not in configured)
    return AppScan(unconfigured=unconfigured, unreadable=unreadable)


def app_class_names(tree: ast.Module) -> list[str]:
    """Names of the module top-level classes whose bases visibly name ``App`` or ``AppSync``."""
    return [
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef) and any(is_app_base(base) for base in node.bases)
    ]


def is_app_base(base: ast.expr) -> bool:
    """Whether a class base is ``App``/``AppSync``, bare or as an attribute, with any subscript stripped."""
    if isinstance(base, ast.Subscript):
        base = base.value
    if isinstance(base, ast.Name):
        return base.id in APP_BASE_NAMES
    if isinstance(base, ast.Attribute):
        return base.attr in APP_BASE_NAMES
    return False


def suggested_app_key(class_name: str, taken: set[str]) -> str:
    """A key that is also a valid instance name, or the first free ``_2``, ``_3``, ... variant of it.

    The class name in snake_case, with characters outside the instance-name charset replaced by ``_``,
    an ``app_`` prefix when it doesn't start with a letter, and room left under the length cap for a suffix.
    """
    base = re.sub(r"[^a-z0-9_]", "_", to_snake(class_name)).strip("_")
    if not base[:1].isalpha():
        base = f"app_{base}".rstrip("_")
    base = base[: INSTANCE_NAME_MAX_LENGTH - SUGGESTED_KEY_SUFFIX_ROOM].rstrip("_")
    key, suffix = base, 2
    while key in taken:
        key = f"{base}_{suffix}"
        suffix += 1
    return key


def unconfigured_app_warning(app_dir: Path, path: Path, class_name: str, key: str) -> str:
    """The startup warning for one unconfigured app class, with an entry under `key` that loads it as pasted.

    The entry reuses `key` as the instance name, so callers pass a key no configured instance name uses either.
    """
    filename = path.relative_to(app_dir.resolve()).as_posix()
    return (
        f"App class {class_name} in {path} is not configured, so it won't run. To run it, add to your config:\n\n"
        f"[hassette.apps.{key}]\n"
        f'filename = "{filename}"\n'
        f'class_name = "{class_name}"\n'
        f'config = {{ instance_name = "{key}" }}\n\n'
        "If this is a base class, configure the apps that subclass it instead. "
        "Set warn_unconfigured = false under [hassette.apps] to turn this warning off."
    )


def app_startup_warnings(apps: "AppsConfig", *, config_files: Iterable[Path], cwd: Path) -> list[str]:
    """Return the startup warnings about the apps directory and the apps found in it.

    One warning per unconfigured app class (when ``apps.warn_unconfigured`` is set), then the missing- or
    empty-directory warning. Unconfigured classes count as apps for the empty-directory check, so a
    newcomer whose only app lacks an entry sees that cause alone, not "No apps found" as well; files the
    scan couldn't parse are named in "No apps found", since a broken app file is its likeliest cause. With
    ``warn_unconfigured`` off the scan doesn't run, so a directory holding only unconfigured classes
    gets "No apps found".

    Each suggested key avoids configured keys, configured instance names, ``[hassette.apps]`` setting names,
    and earlier suggestions. The snippet uses the key as its instance name too, so pasting every snippet gives
    a config that loads.
    """
    scan = AppScan()
    if apps.warn_unconfigured:
        configured = {(manifest.full_path, manifest.class_name) for manifest in apps.manifests.values()}
        scan = find_unconfigured_app_classes(apps.directory, configured)

    # raw entries include ones that failed validation; setting names share the [hassette.apps] table
    taken = {*apps.apps, *apps.manifests, *type(apps).model_fields}
    taken.update(
        name for manifest in apps.manifests.values() for name in configured_instance_names(manifest.app_config)
    )
    warnings: list[str] = []
    for path, class_name in scan.unconfigured:
        key = suggested_app_key(class_name, taken)
        taken.add(key)
        warnings.append(unconfigured_app_warning(apps.directory, path, class_name, key))

    has_apps = bool(apps.manifests or scan.unconfigured)
    if warning := apps_dir_warning(
        apps.directory, has_apps=has_apps, config_files=config_files, cwd=cwd, unreadable=scan.unreadable
    ):
        warnings.append(warning)
    return warnings


def apps_dir_warning(
    apps_dir: Path,
    *,
    has_apps: bool,
    config_files: Iterable[Path],
    cwd: Path,
    unreadable: Sequence[tuple[Path, str]] = (),
) -> str | None:
    """Return the startup warning for an apps directory that is missing or holds no apps, else None.

    The no-apps warning names each `unreadable` file (``(path, error)`` from the scan) and why it failed.
    """
    if warning := missing_apps_dir_warning(apps_dir, config_files=config_files, cwd=cwd):
        return warning
    if has_apps:
        return None
    warning = f"No apps found or configured in apps directory {apps_dir}"
    if unreadable:
        root = apps_dir.resolve()
        noun = "file" if len(unreadable) == 1 else "files"
        warning += f". {len(unreadable)} {noun} could not be scanned:"
        warning += "".join(f"\n  {path.relative_to(root).as_posix()}: {error}" for path, error in unreadable)
    return warning


def missing_apps_dir_warning(apps_dir: Path, *, config_files: Iterable[Path], cwd: Path) -> str | None:
    """Return the warning for an apps directory that doesn't exist, else None.

    The warning also names the directory the same relative path reaches from `cwd`, if one exists:
    a path written in one of `config_files` is relative to that file's directory, and reading it
    from the launch directory instead is the likeliest mistake.
    """
    if apps_dir.is_dir():
        return None
    warning = f"Apps directory {apps_dir} does not exist"
    if hint := cwd_relative_hint(apps_dir, sorted({path.parent for path in config_files}), cwd):
        warning += f". {hint}"
    return warning


def cwd_relative_hint(apps_dir: Path, config_file_dirs: Iterable[Path], cwd: Path) -> str | None:
    """Name the existing directory `apps_dir`'s path reaches when read from `cwd` instead of a file's directory."""
    for file_dir in config_file_dirs:
        relative = os.path.relpath(apps_dir, file_dir)
        candidate = Path(os.path.normpath(cwd / relative))
        if candidate != apps_dir and candidate.is_dir():
            return (
                f"Did you mean {candidate}? A path in a config file is relative to that file's directory, "
                f"so from {file_dir} it is written {os.path.relpath(candidate, file_dir)}"
            )
    return None
