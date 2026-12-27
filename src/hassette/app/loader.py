"""Loading app classes from their files, the record kept per app module, and swapping all app code at once."""

import importlib
import os
import sys
import typing
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from logging import getLogger
from pathlib import Path

from hassette.app.app import App, AppSync
from hassette.app.app_config import AppConfig
from hassette.app.discovery import APP_SCAN_EXCLUDE_DIRS
from hassette.app.module_setup import (
    ensure_namespace_package,
    ensure_on_sys_path,
    file_content_hash,
    module_name_for,
    remove_cached_bytecode,
)
from hassette.exceptions import InvalidInheritanceError
from hassette.utils.stack_frames import installed_dirs

if typing.TYPE_CHECKING:
    from types import ModuleType

    from hassette.config import HassetteConfig
    from hassette.config.classes import AppManifest

LOGGER = getLogger(__name__)
APP_MODULES: "dict[Path, AppModuleRecord]" = {}
"""One record per app module file, keyed by the manifest's module path. Only ``clear_app_module`` removes one."""
INSTALLED_DIRS = tuple(dict.fromkeys(Path(p).resolve() for p in installed_dirs()))
"""Locations whose modules are installed code: the interpreter prefixes and hassette itself.

``is_app_code`` still counts an app root below one."""

FileHashes: typing.TypeAlias = "Mapping[Path, str]"
"""SHA-256 content hashes by resolved file path. Replaced, never mutated, so a failed import can keep the one it saw."""


@dataclass
class AppModuleRecord:
    """What loading one app module produced: the module object, the classes read from it, and its failures.

    A record is current only while ``sys.modules`` maps ``name`` to ``module`` (for a failed import, while
    ``name`` is absent); a load that finds it stale imports again instead of trusting it. A failure recorded
    before the name was resolved (a missing file, say) has no name to check, so it stays current until
    ``forget_failed_import`` or a swap drops it.
    """

    name: str | None
    """The module's canonical dotted name, or None when the load failed before the name was known."""

    module: "ModuleType | None"
    """The module object, or None after an import failure."""

    classes: dict[str, type[App[AppConfig]]] = field(default_factory=dict)
    """The app classes read from ``module`` so far, by class name."""

    class_failures: dict[str, Exception] = field(default_factory=dict)
    """Why a class name failed: missing attribute, not an app class, or a failing ``validate_init_method``."""

    import_failure: Exception | None = None
    """The exception the import (or the read before it) raised; every class in the module fails with it."""

    files_seen: "FileHashes | None" = None
    """After an import failure, what every app-code file held at the time; a later difference may be the fix."""

    def is_current(self) -> bool:
        """Whether ``sys.modules`` still holds the module this record describes."""
        current = sys.modules.get(self.name) if self.name is not None else None
        return current is self.module


def current_module_record(module_path: Path) -> AppModuleRecord | None:
    """Return the module path's record if it still describes the module in ``sys.modules``, else None."""
    record = APP_MODULES.get(module_path)
    if record is None or not record.is_current():
        return None
    return record


def cached_class(module_path: Path, class_name: str) -> type[App[AppConfig]] | None:
    """Return the class an earlier load read from the module, without importing anything.

    Args:
        module_path: The full path to the app module file.
        class_name: The name of the app class.

    Returns:
        The class, or None if no current load of the module produced it.
    """
    record = current_module_record(module_path)
    return record.classes.get(class_name) if record is not None else None


def cached_load_error(module_path: Path, class_name: str) -> Exception | None:
    """Return why an earlier load of the class failed, without importing anything.

    Args:
        module_path: The full path to the app module file.
        class_name: The name of the app class.

    Returns:
        The module's import failure, else the class's own failure, else None.
    """
    record = current_module_record(module_path)
    if record is None:
        return None
    if record.import_failure is not None:
        return record.import_failure
    return record.class_failures.get(class_name)


def clear_app_module(module_path: Path, mod_name: str | None) -> None:
    """Remove an app module from ``sys.modules`` and drop its record, together.

    Dropping both keeps the class cache from outliving (or losing) its module.

    Args:
        module_path: The full path to the app module file.
        mod_name: The module's canonical dotted name, if known.
    """
    if mod_name is not None:
        sys.modules.pop(mod_name, None)
    APP_MODULES.pop(module_path, None)


def app_roots(config: "HassetteConfig") -> frozenset[Path]:
    """The resolved app roots: ``apps.directory`` plus every manifest's ``app_dir``, enabled or not."""
    return frozenset(
        {config.apps.directory.resolve(), *(manifest.app_dir.resolve() for manifest in config.apps.manifests.values())}
    )


def is_app_code(resolved: Path, roots: Iterable[Path]) -> bool:
    """Whether an already resolved path is app code.

    App code lies inside an app root, under no directory the app scan skips, and outside installed locations. The
    skipped names are matched below the root only, so an apps directory that itself sits under one still counts. So
    does one below an installed location, such as ``apps/`` in a project directory that is also the virtual environment.
    """
    for root in roots:
        if not resolved.is_relative_to(root) or not APP_SCAN_EXCLUDE_DIRS.isdisjoint(resolved.relative_to(root).parts):
            continue
        if not any(resolved.is_relative_to(installed) for installed in INSTALLED_DIRS if installed not in root.parents):
            return True
    return False


def hash_app_files(roots: Iterable[Path]) -> FileHashes:
    """The content hash of every app-code ``.py`` file under ``roots``. Reads disk, so call it off the event loop.

    A file that can't be read is left out, the same as one that doesn't exist.
    """
    roots = tuple(roots)
    hashes: dict[Path, str] = {}
    for root in roots:
        # os.walk skips a missing or unreadable directory instead of raising
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [name for name in dirnames if name not in APP_SCAN_EXCLUDE_DIRS]
            for filename in filenames:
                if not filename.endswith(".py"):
                    continue
                try:
                    path = Path(dirpath, filename).resolve()
                    if path not in hashes and is_app_code(path, roots):
                        hashes[path] = file_content_hash(path)
                except OSError as exc:
                    LOGGER.debug("Skipping %s while hashing app files: %s", Path(dirpath, filename), exc)
    return hashes


def app_code_modules(
    roots: Iterable[Path], modules: "Mapping[str, ModuleType]"
) -> "dict[str, tuple[ModuleType, Path]]":
    """Every module in ``modules`` whose file is app code, with that resolved file, by module name.

    A module counts whatever name it was imported under. Each directory is classified once, and only files in an
    app-code directory are resolved: resolving every loaded module's file costs hundreds of milliseconds.
    """
    roots = tuple(roots)
    app_dirs: dict[Path, bool] = {}
    found: dict[str, tuple[ModuleType, Path]] = {}
    for name, module in modules.items():
        raw = getattr(module, "__file__", None)
        # A user's own launch script can sit in the apps directory; it is running, not importable app code.
        if not isinstance(raw, str) or name == "__main__":
            continue
        directory = Path(raw).parent
        if directory not in app_dirs:
            app_dirs[directory] = is_app_code(directory.resolve(), roots)
        if app_dirs[directory] and is_app_code(file := Path(raw).resolve(), roots):
            found[name] = (module, file)
    return found


class CodeGeneration:
    """The app code this process has imported, and the file contents it was imported from.

    One generation is one import of all the app code: ``swap`` evicts every app-code module, so the next import of
    each reads its file again. Every file is hashed before anything imports it, so a save that races an import
    costs one extra swap and is never missed.
    """

    def __init__(self) -> None:
        self.number = 0
        """Rises by one with each swap."""
        self.roots: frozenset[Path] = frozenset()
        """Every app root seen since ``track``. A root that left the config stays: its modules are still loaded."""
        self.hashes: FileHashes | None = None
        """What each app-code file held before its import, or at the last look for one not loaded. None until read."""

    def track(self, roots: frozenset[Path]) -> None:
        """Follow the app code under ``roots``, forgetting the files of an earlier Hassette with other roots."""
        if roots != self.roots:
            self.roots = roots
            self.hashes = None

    def add_roots(self, roots: frozenset[Path]) -> None:
        """Follow ``roots`` too, such as an ``app_dir`` a config edit added."""
        self.roots |= roots

    def version_for(self, _app_key: str) -> int:
        """The version of the code ``app_key`` runs on, one of the inputs an instance is compared by.

        The same for every app, because a swap replaces all of the code. Restarting only the apps that import a
        changed file (#4141) means answering per app here and evicting only their modules in ``swap``.
        """
        return self.number

    def loaded_files(self) -> set[Path]:
        """The app-code ``.py`` files behind the modules in ``sys.modules``."""
        return {file for _, file in app_code_modules(self.roots, sys.modules.copy()).values() if file.suffix == ".py"}

    def read_disk(self) -> tuple[FileHashes, set[Path]]:
        """What every app-code file holds now, and which are loaded. Reads disk, so call it off the event loop."""
        disk = hash_app_files(self.roots)
        # Looked up second: a file running code imported during the scan then keeps its earlier hash, so an edit made
        # since still shows.
        return disk, self.loaded_files()

    def loaded_files_changed(self, disk: FileHashes, loaded: set[Path]) -> bool:
        """Whether a loaded file's content on disk differs from what was imported. A deleted file differs."""
        known = self.hashes or {}
        return any(path in known and disk.get(path) != known[path] for path in loaded)

    def needs_swap(self, disk: FileHashes, loaded: set[Path]) -> bool:
        """Whether a refresh that read ``disk`` has to swap the generation.

        A file nothing loaded doesn't count, unless an import is failing: then the fix may be in any file,
        including one that was just added, so any difference from what the failed import saw counts.
        """
        return self.loaded_files_changed(disk, loaded) or any(
            record.files_seen is not None and record.files_seen != disk
            for record in APP_MODULES.values()
            if record.import_failure is not None
        )

    def record_hashes(self, disk: FileHashes, loaded: set[Path]) -> None:
        """Record what the files nothing has loaded hold now, so importing one later doesn't read as a change.

        A loaded file keeps the hash it was imported from. This also clears what Python cached about the unloaded files,
        so call it before importing anything.
        """
        known = self.hashes or {}
        for path, content_hash in disk.items():
            if path not in loaded and known.get(path, content_hash) != content_hash:
                remove_cached_bytecode(path)
        self.hashes = {**disk, **{path: known[path] for path in loaded if path in known}}
        # A finder caches its directory listing, so a file added within the mtime's resolution would not be found.
        importlib.invalidate_caches()

    def swap(self) -> None:
        """Evict every app-code module, so the next import of each reads its file again.

        For each one this removes its ``sys.modules`` entry and record, the attribute its parent package holds, and
        its cached bytecode. Records with no module (failed imports) go too. A namespace package has no file and
        stays, so later imports still resolve under it.

        The caller has stopped every app first, and hashes the files again (``record_hashes``) before the first import.
        """
        # First, so it happens even if the eviction raises: the pass has already recorded this number on the instances
        # it is about to start.
        self.number += 1
        for name, (module, file) in app_code_modules(self.roots, sys.modules.copy()).items():
            sys.modules.pop(name, None)
            parent_name, _, child = name.rpartition(".")
            parent = sys.modules.get(parent_name)
            if parent is not None and getattr(parent, child, None) is module:
                delattr(parent, child)
            if file.suffix == ".py":
                remove_cached_bytecode(file)
        for path, record in list(APP_MODULES.items()):
            # A failed one always goes, even for a file that links outside the roots: its files_seen would otherwise go
            # stale and make every refresh swap again.
            if record.import_failure is not None or is_app_code(path.resolve(), self.roots):
                clear_app_module(path, record.name)


APP_CODE = CodeGeneration()
"""The process's app code. Module-level like ``sys.modules`` and ``APP_MODULES``, which it describes."""


def forget_failed_import(module_path: Path) -> None:
    """Drop the record of an import that failed, so the next load tries it again from disk."""
    record = APP_MODULES.get(module_path)
    if record is not None and record.import_failure is not None:
        clear_app_module(module_path, record.name)


def load_app_class_from_manifest(app_manifest: "AppManifest", *, config: "HassetteConfig") -> type[App[AppConfig]]:
    """Load the app class specified by the given manifest.

    Args:
        app_manifest: The app manifest.
        config: The Hassette configuration, which names the apps package.

    Returns:
        The app class.
    """
    return load_app_class(
        app_dir=app_manifest.app_dir,
        module_path=app_manifest.full_path,
        class_name=app_manifest.class_name,
        config=config,
        display_name=app_manifest.display_name,
    )


def load_app_class(
    app_dir: Path,
    module_path: Path,
    class_name: str,
    *,
    config: "HassetteConfig",
    display_name: str | None = None,
) -> type[App[AppConfig]]:
    """Import the app's class with a canonical package/module identity so isinstance works.

    The module is imported at most once per generation, and its record is reused after that, failures included.
    ``CodeGeneration.swap`` is what loads an edit, and ``forget_failed_import`` what retries a failure.

    Args:
        app_dir: The root directory containing apps.
        module_path: The full path to the app module file.
        class_name: The name of the app class to load.
        config: The Hassette configuration, which names the apps package. Passed in rather than
            read from context because callers reach the loader from tasks that may not carry the
            Hassette contextvars, such as the import before startup.
        display_name: Optional display name for logging.

    Returns:
        The app class.
    """
    display_name = display_name or class_name
    if not module_path or not class_name:
        raise ValueError(f"App {display_name} is missing filename or class_name")

    record = load_module_record(app_dir, module_path, config.apps.directory.name)
    return read_app_class(record, module_path, class_name)


def load_module_record(app_dir: Path, module_path: Path, pkg_name: str) -> AppModuleRecord:
    """Return the record for an app module, importing it under the apps namespace package when needed.

    A current record is reused as it is. Otherwise this calls ``importlib.import_module``, which imports the module
    or returns the one already in ``sys.modules``. A failure is recorded and re-raised.

    Args:
        app_dir: The root directory containing apps.
        module_path: The full path to the app module file.
        pkg_name: The package name to use (e.g. 'apps')

    Returns:
        The module's current record.
    """
    previous = APP_MODULES.get(module_path)
    if previous is not None and previous.is_current():
        return previous

    mod_name: str | None = None
    try:
        ensure_on_sys_path(app_dir)
        ensure_on_sys_path(app_dir.parent)
        ensure_namespace_package(app_dir, pkg_name)
        mod_name = module_name_for(app_dir, module_path, pkg_name)
        module = importlib.import_module(mod_name)
    except Exception as exc:
        APP_MODULES[module_path] = AppModuleRecord(
            name=mod_name, module=None, import_failure=exc, files_seen=APP_CODE.hashes
        )
        raise

    record = AppModuleRecord(name=mod_name, module=module)
    APP_MODULES[module_path] = record
    return record


def read_app_class(record: AppModuleRecord, module_path: Path, class_name: str) -> type[App[AppConfig]]:
    """Return the named app class from a module record, checking and caching it on first read.

    Raises:
        Exception: The module's import failure, or why the class is unusable (cached on the record).
    """
    if record.import_failure is not None:
        raise record.import_failure
    if (app_class := record.classes.get(class_name)) is not None:
        return app_class
    if (failure := record.class_failures.get(class_name)) is not None:
        raise failure

    try:
        try:
            app_class = getattr(record.module, class_name)
        except AttributeError:
            raise AttributeError(f"Class {class_name} not found in module {record.name} ({module_path})") from None
        if not (isinstance(app_class, type) and issubclass(app_class, App | AppSync)):
            raise TypeError(f"Class {class_name} is not a subclass of App or AppSync")
        validate_init_method(app_class)
    except Exception as exc:
        record.class_failures[class_name] = exc
        raise

    record.classes[class_name] = app_class
    return app_class


def validate_init_method(cls: type[App]) -> None:
    """Validate the __init__ method of an App subclass.

    Unless the class defines its own `__init__`, this function finds the first `App` subclass after
    `cls` in the method resolution order (MRO), which may be an intermediate user app rather than `App`
    itself. No base listed before that `App` lineage may define `__init__`; if one does, it raises an
    InvalidInheritanceError.

    Args:
        cls: The subclass of App to validate.

    Raises:
        InvalidInheritanceError: If a non-App base listed before the app's App lineage defines
        `__init__`.

    Note:
        A class listed before App (e.g. Pydantic's `BaseModel`) that defines `__init__` would shadow
        `App.__init__`, which `AppHandler` can't handle.
    """
    # framework-defined classes such as AppSync are exempt: their MRO is controlled here
    if cls.__module__.startswith("hassette."):
        return

    # the subclass defines its own __init__, so nothing earlier in the MRO can shadow App's
    if "__init__" in cls.__dict__:
        return

    mro = cls.mro()
    first_app_base_index = next(i for i, base in enumerate(mro) if i != 0 and issubclass(base, App))

    for base in mro[1:first_app_base_index]:
        if "__init__" not in base.__dict__:
            continue

        raise InvalidInheritanceError(
            f"{cls.__name__} inherits from {base.__name__} before App. "
            f"This causes {base.__name__}.__init__ to override App.__init__. "
            f"Put App before {base.__name__} in the base class list."
        )
