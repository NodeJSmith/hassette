"""Which files the import graph ties to a changed one, for each way Python can write an import."""

from collections.abc import Mapping
from pathlib import Path

import pytest

from hassette.app.import_graph import (
    ImportRoots,
    SourceFile,
    SourceFiles,
    affected_by,
    find_importers,
    parse_imports,
    read_source,
)

APPS = Path("/srv/project/apps")
ROOTS = ImportRoots(
    search_path=frozenset({APPS, APPS.parent, APPS.parent.parent}),
    app_roots=frozenset({APPS}),
    packages=frozenset({"apps"}),
)


def read_all(sources: Mapping[str, str]) -> SourceFiles:
    """The files as a scan would describe them, by name below the apps directory."""
    return {
        APPS / name: read_source(source.encode(), path=APPS / name, locations=[APPS / name])
        for name, source in sources.items()
    }


def affected(sources: Mapping[str, str], changed: str, *earlier: SourceFiles, roots: ImportRoots = ROOTS) -> set[str]:
    """The names of the files affected by a change to ``changed``."""
    reached = affected_by([APPS / changed], find_importers(read_all(sources), earlier, roots))
    return {str(path.relative_to(APPS)) for path in reached}


@pytest.mark.parametrize(
    "source",
    [
        "import helper",
        "import helper as h",
        "from helper import x",
        "from helper import *",
        "from apps.helper import x",
        "import apps.helper",
        "from apps import helper",
        "from . import helper",
        "from .helper import x",
        "from project.apps import helper",
        "def later():\n    import helper",
        "try:\n    import helper\nexcept ImportError:\n    helper = None",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from helper import x",
    ],
)
def test_every_way_to_import_a_file_ties_the_importer_to_it(source: str) -> None:
    files = {"helper.py": "", "app.py": source, "other.py": "import json"}

    assert affected(files, "helper.py") == {"helper.py", "app.py"}


def test_the_change_passes_through_files_in_between() -> None:
    files = {"base.py": "", "middle.py": "import base", "app.py": "import middle", "other.py": ""}

    assert affected(files, "base.py") == {"base.py", "middle.py", "app.py"}
    assert affected(files, "app.py") == {"app.py"}


def test_files_that_import_each_other_are_affected_together() -> None:
    files = {"one.py": "import two", "two.py": "import one", "app.py": "import two"}

    assert affected(files, "one.py") == {"one.py", "two.py", "app.py"}


def test_every_file_in_a_package_depends_on_the_inits_above_it() -> None:
    files = {
        "pkg/__init__.py": "",
        "pkg/sub/__init__.py": "",
        "pkg/sub/deep.py": "",
        "pkg/side.py": "",
        "app.py": "from pkg.sub.deep import x",
        "other.py": "",
    }

    assert affected(files, "pkg/__init__.py") == files.keys() - {"other.py"}
    assert affected(files, "pkg/sub/__init__.py") == {"pkg/sub/__init__.py", "pkg/sub/deep.py", "app.py"}


def test_a_from_import_depends_on_both_the_package_and_the_file_of_that_name() -> None:
    files = {"pkg/__init__.py": "", "pkg/name.py": "", "app.py": "from pkg import name"}

    assert "app.py" in affected(files, "pkg/__init__.py")
    assert "app.py" in affected(files, "pkg/name.py")


@pytest.mark.parametrize(
    ("importer", "source", "imported"),
    [
        ("pkg/__init__.py", "from . import helper", "pkg/helper.py"),
        ("pkg/__init__.py", "from .helper import x", "pkg/helper.py"),
        ("pkg/app.py", "from . import helper", "pkg/helper.py"),
        ("pkg/sub/app.py", "from ..helper import x", "pkg/helper.py"),
        ("pkg/app.py", "from .. import helper", "helper.py"),
    ],
)
def test_a_relative_import_starts_from_the_importers_package(importer: str, source: str, imported: str) -> None:
    files = {"helper.py": "", "pkg/helper.py": "", importer: source}
    unrelated = "helper.py" if imported == "pkg/helper.py" else "pkg/helper.py"

    assert importer in affected(files, imported)
    assert importer not in affected(files, unrelated)


def test_a_relative_import_past_the_top_package_imports_nothing() -> None:
    files = {"helper.py": "", "app.py": "from ........ import helper"}

    assert affected(files, "helper.py") == {"helper.py"}


def test_a_file_that_does_not_exist_yet_is_tied_to_the_app_that_names_it_once_it_does() -> None:
    before = {"app.py": "import missing"}

    assert affected({**before, "missing.py": ""}, "missing.py", read_all(before)) == {"missing.py", "app.py"}


def test_a_deleted_file_still_reaches_the_app_that_names_it() -> None:
    before = read_all({"app.py": "import gone", "gone.py": ""})

    assert affected({"app.py": "import gone"}, "gone.py", before) == {"gone.py", "app.py"}


def test_an_import_across_two_app_directories_goes_through_the_shared_package() -> None:
    """Each app_dir is a root of the same package, so ``apps.helper`` can come from another app's directory."""
    second = APPS.parent / "more"
    roots = ImportRoots(ROOTS.search_path | {second}, frozenset({APPS, second}), ROOTS.packages)
    helper, app = APPS / "helper.py", second / "app.py"
    disk = {
        helper: read_source(b"", path=helper, locations=[helper]),
        app: read_source(b"from . import helper", path=app, locations=[app]),
    }

    assert affected_by([helper], find_importers(disk, [], roots)) == {helper, app}


def test_a_linked_file_is_imported_by_the_links_name() -> None:
    real, link, app = APPS / "real.py", APPS / "alias.py", APPS / "app.py"
    disk = {
        real: read_source(b"", path=real, locations=[real, link]),
        app: read_source(b"import alias", path=app, locations=[app]),
    }

    assert affected_by([real], find_importers(disk, [], ROOTS)) == {real, app}


@pytest.mark.parametrize("content", [b"def broken(:\n", b"import helper\x00", b"\xff\xfe"])
def test_a_file_that_does_not_parse_has_no_imports(content: bytes) -> None:
    assert parse_imports(content, APPS / "app.py") == frozenset()


def test_a_broken_file_still_reaches_what_imports_it() -> None:
    assert affected({"helper.py": "def broken(:", "app.py": "import helper"}, "helper.py") == {"helper.py", "app.py"}


def test_unchanged_content_is_not_parsed_again() -> None:
    path = APPS / "app.py"
    marker = parse_imports(b"import something_else", path)
    previous = SourceFile(read_source(b"import helper", path=path, locations=[path]).content_hash, marker, frozenset())

    assert read_source(b"import helper", path=path, locations=[path], previous=previous).imports == marker
