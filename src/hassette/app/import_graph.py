"""Which app files are affected by a change, read from their import statements without importing anything.

A file's imports are kept as names and matched to files only when a change is looked at, so a file that was just added,
moved or deleted is tied to the files that name it. Every way of reading an import counts: ``from pkg import name``
depends on both ``pkg`` and ``pkg/name.py``. Too many dependencies cost a restart, and a missing one leaves an app on
old code. What import statements can't show (a name computed or held in a string) isn't looked for.
"""

import ast
import hashlib
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from logging import getLogger
from pathlib import Path

LOGGER = getLogger(__name__)


@dataclass(frozen=True)
class ImportStatement:
    """One ``import`` or ``from ... import`` as written, before a relative one is tied to a package."""

    module: str
    """The module named, or an empty string for ``from . import name``."""
    names: tuple[str, ...] = ()
    """What ``from`` takes from it, without a ``*``."""
    level: int = 0
    """How many leading dots the import has."""

    def candidates(self, package: str) -> Iterator[str]:
        """Every module name this may import when it runs in ``package``, parent packages included."""
        base = self.module
        if self.level:
            parts = package.split(".") if package else []
            if self.level > len(parts):
                return  # beyond the top-level package, so Python refuses it too
            base = ".".join([*parts[: len(parts) - self.level + 1], *([base] if base else [])])
        yield from with_parents(base)
        yield from (f"{base}.{name}" for name in self.names)


@dataclass(frozen=True)
class SourceFile:
    """An app file as one read of the disk found it. Two that differ in any way count as a change to the file."""

    content_hash: str
    imports: frozenset[ImportStatement]
    """Empty for a file that doesn't parse. It can't be imported either, and the save that fixes it is a change."""
    locations: frozenset[Path]
    """Every path that leads to the file, through links too. A module is named after the path it was found by."""


SourceFiles = Mapping[Path, SourceFile]
"""App files by resolved path. Replaced, never mutated."""


@dataclass(frozen=True)
class ImportRoots:
    """Where imports of app files are looked up, which decides the names each file can be imported by."""

    search_path: frozenset[Path]
    """The resolved ``sys.path`` directories, including the ones loading an app adds."""
    app_roots: frozenset[Path]
    """``apps.directory`` and every ``app_dir``. Each one's files are also importable under ``packages``."""
    packages: frozenset[str]
    """The names of the package that holds every app root."""

    def names_of(self, source: SourceFile) -> dict[str, str]:
        """Every module name the file can be imported by, each with the package its relative imports start from."""
        names: dict[str, str] = {}
        for location in source.locations:
            found = [
                dotted_name(location.relative_to(directory))
                for directory in self.search_path
                if location.is_relative_to(directory)
            ]
            for directory in self.app_roots:
                if location.is_relative_to(directory):
                    name = dotted_name(location.relative_to(directory))
                    found += [f"{package}.{name}" if name else package for package in self.packages]
            is_package = location.name == "__init__.py"
            names |= {name: name if is_package else name.rpartition(".")[0] for name in found if name}
        return names


def with_parents(module: str) -> Iterator[str]:
    """``a``, ``a.b`` and ``a.b.c`` for ``a.b.c``: importing a module runs every package above it first."""
    parts = module.split(".") if module else []
    for end in range(1, len(parts) + 1):
        yield ".".join(parts[:end])


def dotted_name(relative: Path) -> str:
    """The module name of a file at ``relative`` below an import directory; empty for that directory's own init."""
    parts = relative.with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def hash_source(content: bytes) -> str:
    """The hash a file's content is compared by."""
    return hashlib.sha256(content).hexdigest()


def read_source(
    content: bytes, *, path: Path, locations: Iterable[Path], previous: SourceFile | None = None
) -> SourceFile:
    """Describe a file's content, reusing the imports of ``previous`` when it holds the same content."""
    content_hash = hash_source(content)
    if previous is not None and previous.content_hash == content_hash:
        return SourceFile(content_hash, previous.imports, frozenset(locations))
    return SourceFile(content_hash, parse_imports(content, path), frozenset(locations))


def parse_imports(content: bytes, path: Path) -> frozenset[ImportStatement]:
    """Every import statement in a file, including those inside functions, ``try`` blocks and ``TYPE_CHECKING``."""
    try:
        tree = ast.parse(content, filename=str(path))
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        LOGGER.debug("Reading no imports from %s, which doesn't parse: %s", path, exc)
        return frozenset()
    found: set[ImportStatement] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(ImportStatement(alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names = tuple(alias.name for alias in node.names if alias.name != "*")
            found.add(ImportStatement(node.module or "", names, node.level))
    return frozenset(found)


def find_importers(disk: SourceFiles, earlier: Iterable[SourceFiles], roots: ImportRoots) -> dict[Path, set[Path]]:
    """For each file, the files on disk that import it directly, counting a submodule as importing its packages.

    Args:
        disk: The app files as they are now. Only these have importers read from them: a loaded file whose imports
            differ from disk has itself changed.
        earlier: Earlier reads, so an import of a file that was since deleted or moved still leads to it.
        roots: Where the files can be imported from.
    """
    names = {path: roots.names_of(source) for path, source in disk.items()}
    files_by_name: defaultdict[str, set[Path]] = defaultdict(set)
    for path, path_names in names.items():
        for name in path_names:
            files_by_name[name].add(path)
    for files in earlier:
        for path, source in files.items():
            if disk.get(path) != source:
                for name in roots.names_of(source):
                    files_by_name[name].add(path)

    importers: defaultdict[Path, set[Path]] = defaultdict(set)
    for path, source in disk.items():
        wanted: set[str] = set()
        for name, package in names[path].items():
            # Importing a file runs every package above it first, so an edited __init__.py reaches its submodules.
            wanted.update(with_parents(name.rpartition(".")[0]))
            for statement in source.imports:
                wanted.update(statement.candidates(package))
        for name in wanted & files_by_name.keys():
            for imported in files_by_name[name]:
                importers[imported].add(path)
    return dict(importers)


def affected_by(changed: Iterable[Path], importers: Mapping[Path, Iterable[Path]]) -> frozenset[Path]:
    """The changed files, and every file that imports one of them directly or through other files."""
    affected: set[Path] = set()
    waiting = list(changed)
    while waiting:
        path = waiting.pop()
        if path not in affected:
            affected.add(path)
            waiting.extend(importers.get(path, ()))
    return frozenset(affected)
