"""Loading app classes from their files, the record kept per app module, and swapping changed app code."""

import importlib
import os
import sys
import typing
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from importlib.machinery import NamespaceLoader
from logging import getLogger
from pathlib import Path
from typing import NamedTuple

from whenever import Instant

from hassette.app.app import App, AppSync
from hassette.app.app_config import AppConfig
from hassette.app.discovery import APP_SCAN_EXCLUDE_DIRS
from hassette.app.import_graph import (
    ImportRoots,
    SourceFile,
    SourceFiles,
    affected_by,
    find_importers,
    hash_source,
    read_source,
    with_parents,
)
from hassette.app.module_setup import (
    drop_from_sys_path,
    ensure_namespace_package,
    ensure_on_sys_path,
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


def import_dirs(app_dir: Path) -> tuple[Path, Path]:
    """The directories that loading an app adds to ``sys.path``, in the order they're added."""
    return app_dir, app_dir.parent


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


def find_app_files(roots: Iterable[Path]) -> tuple[Mapping[Path, set[Path]], set[tuple[Path, Path]]]:
    """Find every app-code ``.py`` file under ``roots``, without opening any. Walks the disk.

    Returns:
        By resolved file, the paths it was found at, and each linked directory with what it resolves to.
    """
    roots = tuple(roots)
    locations: defaultdict[Path, set[Path]] = defaultdict(set)
    linked_dirs: set[tuple[Path, Path]] = set()
    for root in roots:
        # os.walk skips a missing or unreadable directory instead of raising
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [name for name in dirnames if name not in APP_SCAN_EXCLUDE_DIRS]
            directories = [Path(dirpath, name) for name in dirnames]
            linked_dirs |= {(link, Path(os.path.realpath(link))) for link in directories if link.is_symlink()}
            for filename in filenames:
                if not filename.endswith(".py"):
                    continue
                location = Path(dirpath, filename)
                try:
                    path = location.resolve()
                except (OSError, RuntimeError) as exc:  # a link that leads back to itself
                    LOGGER.debug("Skipping %s while reading app files: %s", location, exc)
                    continue
                if is_app_code(path, roots):
                    locations[path].add(location)
    return locations, linked_dirs


def read_app_files(roots: Iterable[Path], known: SourceFiles) -> SourceFiles:
    """Every app-code ``.py`` file under ``roots``. Reads disk, so call it off the event loop.

    A file that can't be read is left out, the same as one that doesn't exist. One whose content matches ``known``
    isn't parsed again.
    """
    locations, linked_dirs = find_app_files(roots)
    files: dict[Path, SourceFile] = {}
    for path, found_at in locations.items():
        try:
            content = path.read_bytes()
        except OSError as exc:
            LOGGER.debug("Skipping %s while reading app files: %s", path, exc)
            continue
        files[path] = read_source(
            content, path=path, locations=with_linked_paths({path, *found_at}, linked_dirs), previous=known.get(path)
        )
    return files


def hash_file(path: Path) -> str:
    """The hash of what a file holds now, comparable with ``SourceFile.content_hash``."""
    return hash_source(path.read_bytes())


def with_linked_paths(places: Iterable[Path], linked_dirs: Collection[tuple[Path, Path]]) -> set[Path]:
    """``places``, and the other paths to them through ``linked_dirs``, pairs of a link and its resolved target.

    ``os.walk`` doesn't enter a linked directory, but its files can be imported through it, and through one link below
    another. No path enters the same directory through a link twice, so links that form a loop end.
    """
    found: set[Path] = set()
    waiting: list[tuple[Path, frozenset[Path]]] = [(place, frozenset()) for place in places]
    while waiting:
        place, entered = waiting.pop()
        found.add(place)
        waiting += [
            (link / place.relative_to(target), entered | {target})
            for link, target in linked_dirs
            if target not in entered and place.is_relative_to(target)
        ]
    return found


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


@dataclass(frozen=True)
class CodeChange:
    """What a refresh found changed in the app code."""

    affected: frozenset[Path] = frozenset()
    """The files to load again: the changed ones and all that import them, whether or not they are loaded."""
    reach: Mapping[Path, frozenset[Path]] = field(default_factory=dict)
    """By changed file, the part of ``affected`` it accounts for. Empty for a reload of everything."""


class FileStamp(NamedTuple):
    """What says whether a file may have changed since it was last read, without opening it."""

    mtime_ns: int
    ctime_ns: int
    """Moves even when a tool sets the modification time back, as a copy that keeps times does."""
    size: int


class CodeGeneration:
    """The app code this process has imported, what each file held when it was, and a version for each file.

    ``swap`` evicts the files it is given, so the next import of each reads it again; the rest stay loaded, along with
    their module-level state. Every file is read here before anything imports it, so a save that races an import
    costs one extra swap and is never missed.
    """

    def __init__(self) -> None:
        self.swaps = 0
        """How many swaps there have been."""
        self.versions: dict[Path, int] = {}
        """The number of the last swap each file was part of. No two swaps share one, so an app file that is a link and
        is pointed at another file gets a version it never had."""
        self.roots: frozenset[Path] = frozenset()
        """Every resolved app root seen since ``track``, current or not: an old one's modules may still be loaded."""
        self.current_roots: frozenset[Path] = frozenset()
        """What the config's app directories resolve to now. A file under none of them reads as deleted."""
        self.packages: frozenset[str] = frozenset()
        """The names the app roots are importable under: ``apps.directory``'s, and any it had before a config edit."""
        self.files: SourceFiles | None = None
        """What each app-code file held before its import, or at the last look for one not loaded. None until read."""
        self.applied: SourceFiles | None = None
        """What the last refresh acted on, or the first read before any has.

        ``files`` moves on whenever the disk is looked at, so by itself it would forget a fix that a start of another
        app saw first, or one saved while a refresh was stopping apps.
        """
        self.hash_cache: dict[Path, tuple[FileStamp, str]] = {}
        """What ``unread_files`` last found in each file, and the stamp the file had then."""

    def track(self, config: "HassetteConfig") -> None:
        """Follow the app code ``config`` names, forgetting the files of an earlier Hassette with other roots."""
        roots = app_roots(config)
        if roots != self.roots:
            self.roots = roots
            self.packages = frozenset()
            self.files = self.applied = None
        self.add_roots(config)

    def add_roots(self, config: "HassetteConfig") -> None:
        """Follow the app roots ``config`` names now, such as an ``app_dir`` an edit added or a link that moved."""
        self.current_roots = app_roots(config)
        self.roots |= self.current_roots
        self.packages |= {config.apps.directory.name}

    def version_for(self, app_file: Path, swapping: Collection[Path] = ()) -> int:
        """The version of the code an app runs on, one of the inputs an instance is compared by.

        Args:
            app_file: The app's own resolved file. It is affected whenever anything it imports is, so its number
                covers all of the app's code.
            swapping: The files a coming ``swap`` will be given, to get the version the app has after it.
        """
        return self.swaps + 1 if app_file in swapping else self.versions.get(app_file, 0)

    def loaded_files(self) -> frozenset[Path]:
        """The app-code files behind the modules in ``sys.modules``."""
        return frozenset(file for _, file in app_code_modules(self.roots, sys.modules.copy()).values())

    def read_disk(self) -> tuple[SourceFiles, frozenset[Path]]:
        """What every app-code file holds now, and which are loaded. Reads disk, so call it off the event loop."""
        disk = read_app_files(self.current_roots, self.files or {})
        # Looked up second: a file running code imported during the scan then keeps its earlier content, so an edit made
        # since still shows.
        return disk, self.loaded_files()

    def changes_since_refresh(self, disk: SourceFiles) -> CodeChange:
        """What a refresh that read ``disk`` has to load. Slow when something changed, so call it off the event loop.

        A file counts as changed when it differs from what it was imported from or from what the last refresh acted
        on. It needn't be loaded: a failed app is waiting for exactly such a file, perhaps one that didn't exist.
        """
        if self.files is None or self.applied is None:
            return CodeChange()  # nothing has been read, so nothing was imported from an older version
        changed = differing(disk, self.files) | differing(disk, self.applied)
        if not changed:
            return CodeChange()
        importers = self.importers(disk)
        reach = {path: affected_by([path], importers) for path in changed}
        return CodeChange(frozenset().union(*reach.values()), reach)

    def outdated_files(self, disk: SourceFiles, loaded: Collection[Path]) -> frozenset[Path]:
        """The files that would run newer code if they were loaded again: they, or files they import, changed on disk.

        Only loaded files count as changed here. An app whose import failed reads its file afresh when it starts.
        """
        known = self.files or {}
        changed = {path for path in loaded if path in known and disk.get(path) != known[path]}
        return affected_by(changed, self.importers(disk)) if changed else frozenset()

    def unread_files(self) -> dict[Path, Instant | None]:
        """The app-code files edited since they were loaded, with when each was saved. Call it off the event loop.

        A loaded file is compared with what it was imported from, and any other with what the last refresh saw, so one
        that no app imports is listed too until a refresh. A deleted file is listed only while it is loaded, and has
        no save time.

        Cheap enough to ask for on every page load: it opens only the files whose stamp changed since the last call.
        """
        # Looked up first: a file is recorded before it is imported, so one that is loaded here has its content below.
        loaded = self.loaded_files()
        known, applied = self.files, self.applied
        if known is None or applied is None:
            return {}  # nothing has been read, so nothing was imported from an older version
        found, linked_dirs = find_app_files(self.current_roots)
        unread: dict[Path, Instant | None] = {}
        for path, found_at in found.items():
            if path in loaded and path not in known:
                continue  # imported before it was first read, so there is nothing to compare it with
            before = (known if path in loaded else applied).get(path)
            try:
                stat = path.stat()
                content_hash = self.current_hash(path, FileStamp(stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size))
            except FileNotFoundError:  # a link still leads to it
                if path in loaded:
                    unread[path] = None
                continue
            except OSError as exc:
                LOGGER.debug("Skipping %s while looking for unread edits: %s", path, exc)
                continue
            locations = frozenset(
                with_linked_paths({path, *found_at}, linked_dirs)
            )  # these change when a link is moved
            if before is None or before.content_hash != content_hash or before.locations != locations:
                unread[path] = Instant.from_timestamp(stat.st_mtime)
        unread |= {path: None for path in loaded if path in known and path not in found and not path.exists()}
        return dict(sorted(unread.items()))

    def current_hash(self, path: Path, stamp: "FileStamp") -> str:
        """The hash of what ``path`` holds, read again only if ``stamp`` differs from the last time."""
        seen = self.hash_cache.get(path)
        if seen is not None and seen[0] == stamp:
            return seen[1]
        content_hash = hash_file(path)
        # The stamp was taken before the read, so a save in between shows as a new stamp next time.
        self.hash_cache[path] = (stamp, content_hash)
        return content_hash

    def importers(self, disk: SourceFiles) -> dict[Path, set[Path]]:
        """Which files on disk import each file directly."""
        # Loading an app adds its app_dir and the directory above to sys.path. One that hasn't loaded yet counts too.
        added = {directory for root in self.roots for directory in import_dirs(root)}
        search_path = frozenset({Path(entry).resolve() for entry in sys.path} | added)
        return find_importers(
            disk, [self.files or {}, self.applied or {}], ImportRoots(search_path, self.roots, self.packages)
        )

    def all_files(self, disk: SourceFiles, loaded: Collection[Path]) -> frozenset[Path]:
        """Every app-code file known: on disk, loaded, or there at an earlier look."""
        return frozenset({*disk, *loaded, *(self.files or {}), *(self.applied or {})})

    def prepare_for_import(self, disk: SourceFiles, loaded: Collection[Path]) -> None:
        """Record what the files nothing has loaded hold now, so importing one later doesn't read as a change.

        A loaded file keeps the content it was imported from. This also clears what Python cached about the unloaded
        files, so call it before importing anything.
        """
        known = self.files or {}
        for path, source in disk.items():
            if path not in loaded and known.get(path, source) != source:
                remove_cached_bytecode(path)
        self.files = {**disk, **{path: known[path] for path in loaded if path in known}}
        if self.applied is None:
            self.applied = disk
        # A finder caches its directory listing, so a file added within the mtime's resolution would not be found.
        importlib.invalidate_caches()

    def swap(self, affected: Collection[Path]) -> None:
        """Evict the ``affected`` files, so the next import of each reads it again. Their failed imports are forgotten.

        App roots that are no longer current come off the import paths too.

        For each module loaded from one, under whatever name, this removes its ``sys.modules`` entry and record, the
        attribute its parent package holds, and its cached bytecode. A namespace package has no file and stays, so
        later imports still resolve under it, unless it gained an ``__init__.py`` or a package above it was evicted.

        ``affected`` must include every importer of each file in it, or an importer left loaded keeps the old module.
        The caller has stopped every app that runs on them, and calls ``prepare_for_import`` with a new read of the disk
        before the first import.
        """
        # First, so it happens even if the eviction raises: the pass has already recorded these versions on the
        # instances it is about to start.
        self.swaps += 1
        self.versions |= dict.fromkeys(affected, self.swaps)
        evicted = set(self.namespaces_given_an_init(affected))
        for name in evicted:
            evict_module(name)
        import_paths = self.paths_leading_to(affected)
        for path in import_paths:  # a file whose import failed has bytecode but no module to find it by
            remove_cached_bytecode(Path(path))
        for name, (module, file) in app_code_modules(self.roots, sys.modules.copy()).items():
            # A module imported through a link that has since moved or gone no longer resolves to the affected file.
            if file not in affected and module.__file__ not in import_paths:
                continue
            evict_module(name)
            evicted.add(name)
            if file.suffix == ".py" and module.__file__ is not None:
                remove_cached_bytecode(Path(module.__file__))  # it sits beside the path imported, which can be a link
        # A nested namespace finds its files through its parent package, so it can't outlive it.
        for name, module in sys.modules.copy().items():
            if getattr(module, "__file__", None) is None and not evicted.isdisjoint(with_parents(name)):
                evict_module(name)
        for path, record in list(APP_MODULES.items()):
            if path.resolve() in affected:
                clear_app_module(path, record.name)
        self.forget_old_import_paths()

    def paths_leading_to(self, files: Collection[Path]) -> set[str]:
        """Every path that led to one of ``files`` at an earlier read, links included."""
        reads = (self.files or {}, self.applied or {})
        return {str(place) for read in reads for path in files if path in read for place in read[path].locations}

    def forget_old_import_paths(self) -> None:
        """Take what only an earlier app root needed off ``sys.path`` and off the packages that hold every root.

        A root is no longer current once the config stops naming it or a link to it moves. Left in place, its files
        would be found before those of the root that replaced it.
        """
        drop_from_sys_path(unless_in={directory for root in self.current_roots for directory in import_dirs(root)})
        old_roots = {str(root) for root in self.roots - self.current_roots}
        for name in self.packages:
            # Until an app loads, another module can have the name, and it may be no package.
            paths = getattr(sys.modules.get(name), "__path__", [])
            paths[:] = [entry for entry in paths if entry not in old_roots]

    def namespaces_given_an_init(self, affected: Collection[Path]) -> list[str]:
        """The loaded namespace packages whose directory now holds one of the ``affected`` files as its init.

        Left loaded, the namespace would stand in for the package and its ``__init__.py`` would never run. The packages
        Hassette makes for the app roots stay: they hold every root, and no init is run for them.
        """
        directories = {file.parent for file in affected if file.name == "__init__.py"}
        if not directories:
            return []
        return [
            name
            for name, module in sys.modules.copy().items()
            if name not in self.packages
            and isinstance(getattr(getattr(module, "__spec__", None), "loader", None), NamespaceLoader)
            # Reading the path of a nested namespace looks its parent up in sys.modules, and raises if it is gone.
            and all(parent in sys.modules for parent in with_parents(name))
            and any(Path(entry).resolve() in directories for entry in module.__path__)
        ]

    def mark_applied(self, disk: SourceFiles) -> None:
        """Record that a refresh has acted on ``disk``, the read it planned from."""
        self.applied = disk


def evict_module(name: str) -> None:
    """Remove a module from ``sys.modules``, and the attribute its parent package holds for it."""
    module = sys.modules.pop(name, None)
    parent_name, _, child = name.rpartition(".")
    parent = sys.modules.get(parent_name)
    if parent is not None and getattr(parent, child, None) is module:
        delattr(parent, child)


def differing(left: SourceFiles, right: SourceFiles) -> set[Path]:
    """The files that differ between two reads, including those only one of them has."""
    return {path for path in left.keys() | right.keys() if left.get(path) != right.get(path)}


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

    The module is imported once, and its record is reused after that, failures included.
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
        for directory in import_dirs(app_dir):
            ensure_on_sys_path(directory)
        ensure_namespace_package(app_dir, pkg_name)
        mod_name = module_name_for(app_dir, module_path, pkg_name)
        module = importlib.import_module(mod_name)
    except Exception as exc:
        APP_MODULES[module_path] = AppModuleRecord(name=mod_name, module=None, import_failure=exc)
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
