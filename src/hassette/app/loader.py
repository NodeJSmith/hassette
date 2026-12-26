"""Loading app classes from their files, and the one record kept per loaded app module."""

import importlib
import sys
import typing
from dataclasses import dataclass, field
from logging import getLogger
from pathlib import Path

from hassette.app.app import App, AppSync
from hassette.app.app_config import AppConfig
from hassette.app.module_setup import (
    ensure_namespace_package,
    ensure_on_sys_path,
    file_content_hash,
    module_name_for,
    remove_cached_bytecode,
)
from hassette.exceptions import InvalidInheritanceError

if typing.TYPE_CHECKING:
    from types import ModuleType

    from hassette.config import HassetteConfig
    from hassette.config.classes import AppManifest

LOGGER = getLogger(__name__)
APP_MODULES: "dict[Path, AppModuleRecord]" = {}
"""One record per app module file, keyed by the manifest's module path. Only ``clear_app_module`` removes one."""
LOGGED_HASH_LENGTH = 12
"""How many hex digits of a module's content hash the forced-reload log lines show."""


@dataclass
class AppModuleRecord:
    """What loading one app module produced: the module object, the classes read from it, and its failures.

    A record is current only while ``sys.modules`` maps ``name`` to ``module`` (for a failed import, while
    ``name`` is absent); a load that finds it stale imports again instead of trusting it. A failure recorded
    before the name was resolved (a missing file, say) has no name to check, so it stays current until a
    forced load retries it.
    """

    name: str | None
    """The module's canonical dotted name, or None when the load failed before the name was known."""

    module: "ModuleType | None"
    """The module object, or None after an import failure."""

    content_hash: str | None = None
    """SHA-256 of the file's bytes, read before the import that produced ``module``. None when this record
    adopted a module someone else imported, or after a failure, so a forced load always re-imports it."""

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

    The only code that removes app modules, so the class cache never outlives (or loses) its module.

    Args:
        module_path: The full path to the app module file.
        mod_name: The module's canonical dotted name, if known.
    """
    if mod_name is not None:
        sys.modules.pop(mod_name, None)
    APP_MODULES.pop(module_path, None)


def load_app_class_from_manifest(
    app_manifest: "AppManifest", *, config: "HassetteConfig", force_reload: bool = False
) -> type[App[AppConfig]]:
    """Load the app class specified by the given manifest.

    Args:
        app_manifest: The app manifest.
        config: The Hassette configuration, which names the apps package.
        force_reload: Whether to force reloading the module if already loaded.

    Returns:
        The app class.
    """
    return load_app_class(
        app_dir=app_manifest.app_dir,
        module_path=app_manifest.full_path,
        class_name=app_manifest.class_name,
        config=config,
        display_name=app_manifest.display_name,
        force_reload=force_reload,
    )


def load_app_class(
    app_dir: Path,
    module_path: Path,
    class_name: str,
    *,
    config: "HassetteConfig",
    display_name: str | None = None,
    force_reload: bool = False,
) -> type[App[AppConfig]]:
    """Import the app's class with a canonical package/module identity so isinstance works.

    A plain load imports the module at most once and reuses its record after that, failures included. A
    forced load re-imports the module only if its file changed since the last successful import, or that
    import failed (see ``load_module_record``).

    Args:
        app_dir: The root directory containing apps.
        module_path: The full path to the app module file.
        class_name: The name of the app class to load.
        config: The Hassette configuration, which names the apps package. Passed in rather than
            read from context because callers reach the loader from tasks that may not carry the
            Hassette contextvars, such as a web request or the startup pre-check.
        display_name: Optional display name for logging.
        force_reload: Whether to re-import the module if its file changed since it was imported.

    Returns:
        The app class.
    """
    display_name = display_name or class_name
    if not module_path or not class_name:
        raise ValueError(f"App {display_name} is missing filename or class_name")

    record = load_module_record(app_dir, module_path, config.apps.directory.name, force_reload=force_reload)
    return read_app_class(record, module_path, class_name)


def load_module_record(app_dir: Path, module_path: Path, pkg_name: str, *, force_reload: bool) -> AppModuleRecord:
    """Return the record for an app module, importing it under the apps namespace package when needed.

    A plain load reuses a current record as it is. Otherwise it calls ``importlib.import_module``, which
    imports the module or returns the one already in ``sys.modules``; only a module this call imported gets a
    content hash. A forced load reuses the record only when its last import succeeded and the file's hash
    still matches; otherwise it removes the module, deletes its cached bytecode, and imports it fresh.

    A failure is recorded and re-raised; the module is not restored to ``sys.modules``.

    Args:
        app_dir: The root directory containing apps.
        module_path: The full path to the app module file.
        pkg_name: The package name to use (e.g. 'apps')
        force_reload: Whether to re-import the module if its file changed or its last import failed.

    Returns:
        The module's current record.
    """
    previous = APP_MODULES.get(module_path)
    if not force_reload and previous is not None and previous.is_current():
        return previous

    mod_name: str | None = None
    try:
        ensure_on_sys_path(app_dir)
        ensure_on_sys_path(app_dir.parent)
        ensure_namespace_package(app_dir, pkg_name)
        mod_name = module_name_for(app_dir, module_path, pkg_name)
        # read before importing, so a save racing the import costs one extra re-import, never a stale hash
        content_hash = file_content_hash(module_path)

        if force_reload:
            if previous is not None and unchanged_since_import(previous, content_hash):
                LOGGER.info(
                    "Forced reload of %s: file unchanged (sha256 %s), reusing the loaded module",
                    mod_name,
                    content_hash[:LOGGED_HASH_LENGTH],
                )
                return previous
            LOGGER.info(
                "Forced reload of %s: re-importing %s (sha256 %s)",
                mod_name,
                module_path,
                content_hash[:LOGGED_HASH_LENGTH],
            )
            clear_app_module(module_path, mod_name)
            remove_cached_bytecode(module_path)

        # A module already in sys.modules was imported by someone else (another app module's import), so its
        # bytes may predate this hash. Only possible on a plain load: a forced load just removed it.
        imported_here = mod_name not in sys.modules
        module = importlib.import_module(mod_name)
    except Exception as exc:
        if force_reload:
            # a failure before the eviction (an unreadable or deleted file) must not leave the old module to be
            # adopted; a deleted file fails before its name resolves, so fall back to the previous record's name
            known_name = mod_name
            if known_name is None and previous is not None:
                known_name = previous.name
            clear_app_module(module_path, known_name)
        APP_MODULES[module_path] = AppModuleRecord(name=mod_name, module=None, import_failure=exc)
        raise

    record = AppModuleRecord(name=mod_name, module=module, content_hash=content_hash if imported_here else None)
    APP_MODULES[module_path] = record
    return record


def unchanged_since_import(record: AppModuleRecord, content_hash: str) -> bool:
    """Whether a record's module was imported here from bytes hashing to ``content_hash`` and is still loaded."""
    return record.import_failure is None and record.content_hash == content_hash and record.is_current()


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
