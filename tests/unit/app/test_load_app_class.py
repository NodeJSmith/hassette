"""How ``load_app_class`` imports and caches app modules, and how a ``CodeGeneration`` replaces them (spec 161, 190)."""

import importlib
import logging
import os
import py_compile
import shutil
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from hassette.app import loader, module_setup
from hassette.app.import_graph import SourceFiles
from hassette.app.loader import (
    CodeGeneration,
    cached_class,
    cached_load_error,
    forget_failed_import,
    is_app_code,
    load_app_class,
    read_app_files,
)
from hassette.testing import make_test_config
from tests.support.app_staging_helpers import clear_app_modules, new_unique_app_dir
from tests.support.helpers import write_app

TWO_APPS_SOURCE = """
from pathlib import Path

from hassette import App

with Path({runs!r}).open("a") as f:
    f.write("x")

VALUE = {value}


class FirstApp(App):
    pass


class SecondApp(App):
    pass
"""

FAILING_SOURCE = """
from pathlib import Path

with Path({runs!r}).open("a") as f:
    f.write("x")

raise RuntimeError("module-level failure")
"""

NOT_A_CLASS_SOURCE = """
def not_an_app():
    return None
"""


IMPORTS_FROM_PACKAGE = """
from hassette import App
from PKG.shared import values


class MainApp(App):
    VALUE = values.VALUE
"""


PLAIN_MAIN = """
from hassette import App


class MainApp(App):
    pass
"""


@dataclass
class AppSandbox:
    """A unique apps package in a temp dir, with a file each test module's top-level code appends to."""

    app_dir: Path
    pkg_name: str
    runs_file: Path
    config: object

    def write(self, filename: str, source: str, **fields: object) -> Path:
        return write_app(self.app_dir, filename, source.format(runs=str(self.runs_file), **fields))

    def load(self, module_path: Path, class_name: str):
        return load_app_class(
            self.app_dir,
            module_path,
            class_name,
            config=self.config,  # pyright: ignore[reportArgumentType]
        )

    def track(self) -> CodeGeneration:
        """A generation following this sandbox, with its files read."""
        code = CodeGeneration()
        code.track(self.config)  # pyright: ignore[reportArgumentType]
        code.prepare_for_import(*code.read_disk())
        return code

    def runs(self) -> int:
        """How many times a module's top-level code ran: each run appends one ``x`` to the runs file."""
        return len(self.runs_file.read_text()) if self.runs_file.exists() else 0


@pytest.fixture
def sandbox(tmp_path: Path) -> Iterator[AppSandbox]:
    pkg_name, app_dir = new_unique_app_dir(tmp_path)
    config = make_test_config(data_dir=tmp_path, apps={"directory": app_dir})
    yield AppSandbox(app_dir=app_dir, pkg_name=pkg_name, runs_file=tmp_path / "runs.txt", config=config)
    clear_app_modules(under=tmp_path)
    sys.modules.pop(pkg_name, None)
    # Left in place, a later test's monkeypatch.syspath_prepend saves these entries and restores them after the loader
    # has dropped them, and their modules then shadow another sandbox's.
    module_setup.drop_from_sys_path(unless_in=())


def plant_stale_bytecode(sandbox: AppSandbox, module_path: Path, stat: os.stat_result) -> None:
    """Leave a .pyc of ``VALUE = 2`` whose recorded mtime and size match a source that now says ``VALUE = 3``.

    That is what a same-size edit within the same second leaves behind.
    """
    sandbox.write(module_path.name, TWO_APPS_SOURCE, value=2)
    os.utime(module_path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    py_compile.compile(str(module_path), doraise=True)
    sandbox.write(module_path.name, TWO_APPS_SOURCE, value=3)
    os.utime(module_path, ns=(stat.st_atime_ns, stat.st_mtime_ns))


def test_class_name_naming_a_function_raises_not_a_subclass_and_caches_the_failure(sandbox: AppSandbox) -> None:
    module_path = sandbox.write("function_app.py", NOT_A_CLASS_SOURCE)

    with pytest.raises(TypeError, match="not a subclass of App or AppSync") as first:
        sandbox.load(module_path, "not_an_app")
    with pytest.raises(TypeError) as second:
        sandbox.load(module_path, "not_an_app")

    assert second.value is first.value
    assert cached_load_error(module_path, "not_an_app") is first.value


def test_missing_class_name_raises_attribute_error_and_caches_the_failure(sandbox: AppSandbox) -> None:
    module_path = sandbox.write("function_app.py", NOT_A_CLASS_SOURCE)

    with pytest.raises(AttributeError, match="Class NoSuchApp not found in module") as first:
        sandbox.load(module_path, "NoSuchApp")
    with pytest.raises(AttributeError) as second:
        sandbox.load(module_path, "NoSuchApp")

    assert second.value is first.value
    assert cached_load_error(module_path, "NoSuchApp") is first.value
    assert cached_class(module_path, "NoSuchApp") is None


def test_a_load_runs_a_module_once_for_every_class_in_it(sandbox: AppSandbox) -> None:
    module_path = sandbox.write("two.py", TWO_APPS_SOURCE, value=1)

    first = sandbox.load(module_path, "FirstApp")
    second = sandbox.load(module_path, "SecondApp")

    assert sandbox.runs() == 1
    assert sys.modules[first.__module__] is sys.modules[second.__module__]
    assert cached_class(module_path, "SecondApp") is second


def test_module_imported_by_another_app_module_is_not_run_again(sandbox: AppSandbox) -> None:
    helper_path = sandbox.write("helper.py", TWO_APPS_SOURCE, value=1)
    main_path = sandbox.write("main.py", f"from {sandbox.pkg_name}.helper import FirstApp as MainApp\n")

    sandbox.load(main_path, "MainApp")
    helper_class = sandbox.load(helper_path, "FirstApp")

    assert sandbox.runs() == 1
    assert sandbox.load(main_path, "MainApp") is helper_class


def test_module_level_failure_is_raised_for_every_class_without_importing_again(sandbox: AppSandbox) -> None:
    module_path = sandbox.write("broken.py", FAILING_SOURCE)

    with pytest.raises(RuntimeError, match="module-level failure") as first:
        sandbox.load(module_path, "FirstApp")
    with pytest.raises(RuntimeError) as second:
        sandbox.load(module_path, "SecondApp")

    assert second.value is first.value
    assert sandbox.runs() == 1
    assert loader.APP_MODULES[module_path].name not in sys.modules


def test_a_failed_import_stays_cached_until_it_is_forgotten(sandbox: AppSandbox) -> None:
    module_path = sandbox.app_dir / "missing.py"
    with pytest.raises(FileNotFoundError) as first:
        sandbox.load(module_path, "FirstApp")
    sandbox.write("missing.py", TWO_APPS_SOURCE, value=1)
    assert cached_load_error(module_path, "FirstApp") is first.value

    forget_failed_import(module_path)

    assert sandbox.load(module_path, "FirstApp").__name__ == "FirstApp"
    assert cached_load_error(module_path, "FirstApp") is None


def test_forgetting_a_failed_import_keeps_a_module_that_loaded(sandbox: AppSandbox) -> None:
    module_path = sandbox.write("two.py", TWO_APPS_SOURCE, value=1)
    app_class = sandbox.load(module_path, "FirstApp")

    forget_failed_import(module_path)

    assert cached_class(module_path, "FirstApp") is app_class


def test_record_is_stale_once_sys_modules_holds_another_module(sandbox: AppSandbox) -> None:
    module_path = sandbox.write("two.py", TWO_APPS_SOURCE, value=1)
    original = sandbox.load(module_path, "FirstApp")
    sys.modules.pop(original.__module__)

    assert cached_class(module_path, "FirstApp") is None
    reloaded = sandbox.load(module_path, "FirstApp")

    assert reloaded is not original
    assert sandbox.runs() == 2


class TestCodeGeneration:
    def test_a_save_racing_the_import_reads_as_a_change(self, sandbox: AppSandbox) -> None:
        """Files are read before the import, so a save landing in between is never taken for the loaded content."""
        module_path = sandbox.write("racy.py", TWO_APPS_SOURCE, value=1)
        code = sandbox.track()
        sandbox.write("racy.py", TWO_APPS_SOURCE, value=66)

        sandbox.load(module_path, "FirstApp")

        assert module_path.resolve() in code.changes_since_refresh(code.read_disk()[0]).affected

    def test_a_swap_ignores_bytecode_for_a_same_size_edit_in_the_same_second(self, sandbox: AppSandbox) -> None:
        """The source loader trusts a .pyc whose recorded mtime and size match, so a swap deletes it first."""
        module_path = sandbox.write("same_size.py", TWO_APPS_SOURCE, value=1)
        stat = module_path.stat()
        code = sandbox.track()
        sandbox.load(module_path, "FirstApp")

        plant_stale_bytecode(sandbox, module_path, stat)
        code.swap(code.all_files(*code.read_disk()))

        assert sys.modules[sandbox.load(module_path, "FirstApp").__module__].VALUE == 3

    def test_an_unloaded_file_edited_since_it_was_read_ignores_its_bytecode(self, sandbox: AppSandbox) -> None:
        """No swap evicts a file that isn't loaded, so noting its new content is what drops the .pyc."""
        module_path = sandbox.write("same_size.py", TWO_APPS_SOURCE, value=1)
        stat = module_path.stat()
        code = sandbox.track()

        plant_stale_bytecode(sandbox, module_path, stat)
        code.prepare_for_import(*code.read_disk())

        assert sys.modules[sandbox.load(module_path, "FirstApp").__module__].VALUE == 3

    def test_unremovable_bytecode_logs_a_warning_and_still_imports(
        self, sandbox: AppSandbox, caplog: pytest.LogCaptureFixture
    ) -> None:
        module_path = sandbox.write("readonly.py", TWO_APPS_SOURCE, value=1)
        code = sandbox.track()
        sandbox.load(module_path, "FirstApp")
        sandbox.write("readonly.py", TWO_APPS_SOURCE, value=22)  # a different size, so the stale .pyc is detected

        with (
            patch.object(Path, "unlink", side_effect=PermissionError("read-only")),
            caplog.at_level(logging.WARNING, logger=module_setup.LOGGER.name),
        ):
            code.swap(code.all_files(*code.read_disk()))

        assert sys.modules[sandbox.load(module_path, "FirstApp").__module__].VALUE == 22
        assert "Could not remove cached bytecode" in caplog.text

    def test_a_swap_clears_the_attribute_on_the_parent_package(self, sandbox: AppSandbox) -> None:
        """``from package import module`` reads that attribute before importing, so it would return the old module."""
        package = sandbox.app_dir / "shared"
        package.mkdir()
        sandbox.write("shared/__init__.py", "")
        sandbox.write("shared/values.py", "VALUE = 1\n")
        main = sandbox.write("main.py", IMPORTS_FROM_PACKAGE.replace("PKG", sandbox.pkg_name))
        code = sandbox.track()
        sandbox.load(main, "MainApp")

        sandbox.write("shared/values.py", "VALUE = 2\n")
        code.swap(code.all_files(*code.read_disk()))

        assert sandbox.load(main, "MainApp").VALUE == 2  # pyright: ignore[reportAttributeAccessIssue]

    @pytest.mark.parametrize("excluded", [".venv", "__pycache__", "node_modules"])
    def test_files_the_app_scan_skips_are_not_app_code(self, sandbox: AppSandbox, excluded: str) -> None:
        kept = sandbox.write("kept.py", "")
        (sandbox.app_dir / excluded).mkdir()
        sandbox.write(f"{excluded}/skipped.py", "")

        assert set(read_app_files([sandbox.app_dir.resolve()], {})) == {kept.resolve()}

    def test_an_apps_directory_below_a_skipped_name_still_counts(self, tmp_path: Path) -> None:
        root = tmp_path / ".venv" / "apps"
        root.mkdir(parents=True)

        assert is_app_code(root / "app.py", [root])

    def test_an_apps_directory_inside_the_python_environment_still_counts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``python -m venv .`` makes the project directory the environment, with the apps directory below it."""
        monkeypatch.setattr(loader, "INSTALLED_DIRS", (tmp_path,))
        root = tmp_path / "apps"

        assert is_app_code(root / "app.py", [root])
        assert not is_app_code(root / "lib" / "site-packages" / "package.py", [root])
        assert not is_app_code(tmp_path / "lib" / "module.py", [tmp_path]), (
            "the environment itself is no apps directory"
        )

    def test_a_file_imported_and_edited_during_the_scan_still_reads_as_changed(self, sandbox: AppSandbox) -> None:
        module_path = sandbox.write("late.py", TWO_APPS_SOURCE, value=1)
        code = sandbox.track()

        def import_and_edit_first(roots: Iterable[Path], known: SourceFiles) -> SourceFiles:
            sandbox.load(module_path, "FirstApp")
            sandbox.write("late.py", TWO_APPS_SOURCE, value=2)
            return read_app_files(roots, known)

        with patch.object(loader, "read_app_files", import_and_edit_first):
            code.prepare_for_import(*code.read_disk())

        assert module_path.resolve() in code.changes_since_refresh(code.read_disk()[0]).affected

    def test_a_swap_evicts_a_file_under_every_name_and_leaves_the_rest_loaded(self, sandbox: AppSandbox) -> None:
        helper = sandbox.write("twice.py", TWO_APPS_SOURCE, value=1)
        kept = sandbox.write("kept.py", TWO_APPS_SOURCE, value=1)
        code = sandbox.track()
        packaged = sandbox.load(helper, "FirstApp")
        kept_class = sandbox.load(kept, "FirstApp")
        importlib.import_module("twice")
        assert {"twice", packaged.__module__} <= sys.modules.keys()

        code.swap({helper.resolve()})

        assert sys.modules.keys().isdisjoint({"twice", packaged.__module__})
        assert sandbox.load(kept, "FirstApp") is kept_class

    def test_a_swap_raises_the_version_of_its_files_only(self, sandbox: AppSandbox) -> None:
        swapped, other = sandbox.app_dir / "swapped.py", sandbox.app_dir / "other.py"
        code = sandbox.track()
        planned = code.version_for(swapped, {swapped})

        code.swap({swapped})

        assert code.version_for(swapped) == planned == 1
        assert code.version_for(other) == 0

    def test_an_app_file_pointed_at_a_new_target_each_time_never_repeats_a_version(self, sandbox: AppSandbox) -> None:
        """A deploy can link the app file to each release in turn, and a repeated version would restart nothing."""
        code = sandbox.track()
        versions: list[int] = []
        link = sandbox.app_dir / "linked_app.py"
        for release in range(3):
            target = sandbox.write(f"release_{release}.py", TWO_APPS_SOURCE, value=release)
            link.unlink(missing_ok=True)
            link.symlink_to(target)
            self.refresh(code)
            versions.append(code.version_for(link.resolve()))

        assert len(set(versions)) == 3

    def test_an_init_added_to_a_namespace_package_runs(self, sandbox: AppSandbox) -> None:
        (sandbox.app_dir / "bare").mkdir()
        sandbox.write("bare/values.py", "VALUE = 1\n")
        main = sandbox.write("main.py", IMPORTS_FROM_PACKAGE.replace("PKG.shared", f"{sandbox.pkg_name}.bare"))
        code = sandbox.track()
        sandbox.load(main, "MainApp")

        init = sandbox.write("bare/__init__.py", "ADDED = True\n")
        change = code.changes_since_refresh(code.read_disk()[0])
        code.swap(change.affected)
        sandbox.load(main, "MainApp")

        assert init.resolve() in change.affected
        assert sys.modules[f"{sandbox.pkg_name}.bare"].ADDED

    def refresh(self, code: CodeGeneration) -> None:
        """What a pass does with the code: plan from one read, swap, and read again."""
        disk, _ = code.read_disk()
        code.swap(code.changes_since_refresh(disk).affected)
        code.prepare_for_import(*code.read_disk())
        code.mark_applied(disk)

    def deploy_nested_namespace(self, sandbox: AppSandbox) -> tuple[CodeGeneration, Path]:
        """An app that imports ``pkg.sub.values``, where ``pkg`` has an init and ``pkg/sub`` has none."""
        (sandbox.app_dir / "pkg" / "sub").mkdir(parents=True)
        sandbox.write("pkg/__init__.py", "VERSION = 1\n")
        sandbox.write("pkg/sub/values.py", "VALUE = 1\n")
        main = sandbox.write("main.py", IMPORTS_FROM_PACKAGE.replace("PKG.shared", f"{sandbox.pkg_name}.pkg.sub"))
        code = sandbox.track()
        sandbox.load(main, "MainApp")
        return code, main

    def test_an_edited_init_leaves_a_namespace_below_it_importable(self, sandbox: AppSandbox) -> None:
        code, main = self.deploy_nested_namespace(sandbox)

        sandbox.write("pkg/__init__.py", "VERSION = 2\n")
        self.refresh(code)
        sandbox.load(main, "MainApp")

        assert sys.modules[f"{sandbox.pkg_name}.pkg"].VERSION == 2

    def test_a_deleted_package_with_a_namespace_below_it_does_not_block_later_swaps(self, sandbox: AppSandbox) -> None:
        code, main = self.deploy_nested_namespace(sandbox)
        main.write_text(TWO_APPS_SOURCE.format(runs=str(sandbox.runs_file), value=1))
        shutil.rmtree(sandbox.app_dir / "pkg")
        self.refresh(code)
        assert not [name for name in sys.modules if name.startswith(f"{sandbox.pkg_name}.pkg")]

        (sandbox.app_dir / "other").mkdir()
        sandbox.write("other/__init__.py", "")
        self.refresh(code)

        assert sandbox.load(main, "FirstApp").__name__ == "FirstApp"

    def test_a_namespace_whose_parent_is_gone_does_not_break_a_swap(self, sandbox: AppSandbox) -> None:
        """Code outside Hassette's control can leave one behind."""
        code, _ = self.deploy_nested_namespace(sandbox)
        sys.modules.pop(f"{sandbox.pkg_name}.pkg")
        (sandbox.app_dir / "other").mkdir()
        sandbox.write("other/__init__.py", "")

        self.refresh(code)

        assert code.changes_since_refresh(code.read_disk()[0]).affected == frozenset()

    def test_a_file_in_a_linked_directory_is_tied_to_what_imports_it_through_the_link(
        self, sandbox: AppSandbox
    ) -> None:
        (sandbox.app_dir / "real").mkdir()
        helper = sandbox.write("real/values.py", "VALUE = 1\n")
        (sandbox.app_dir / "linked").symlink_to(sandbox.app_dir / "real", target_is_directory=True)
        importer = sandbox.write("main.py", "from linked.values import VALUE\n")
        code = sandbox.track()

        sandbox.write("real/values.py", "VALUE = 2\n")

        change = code.changes_since_refresh(code.read_disk()[0])
        assert change.affected == {helper.resolve(), importer.resolve()}

    @pytest.mark.parametrize(
        ("links", "module"),
        [
            pytest.param({"alias": "real", "real/sub": "target"}, "alias.sub.values", id="link-below-a-link"),
            pytest.param({"alias": "real", "real/linked.py": "target/values.py"}, "alias.linked", id="file-link"),
            pytest.param({"alias": "real", "real/sub": "target", "target/up": "."}, "alias.sub.values", id="cycle"),
        ],
    )
    def test_an_import_through_one_link_below_another_is_tied_to_the_file(
        self, sandbox: AppSandbox, links: dict[str, str], module: str
    ) -> None:
        for name in ("real", "target"):
            (sandbox.app_dir / name).mkdir()
        sandbox.write("target/values.py", "VALUE = 1\n")
        for link, target in links.items():
            (sandbox.app_dir / link).symlink_to(sandbox.app_dir / target)
        importer = sandbox.write("main.py", f"from {module} import VALUE\n")
        code = sandbox.track()

        helper = sandbox.write("target/values.py", "VALUE = 2\n")

        change = code.changes_since_refresh(code.read_disk()[0])
        assert change.affected == {helper.resolve(), importer.resolve()}

    def test_an_import_through_a_deleted_link_fails(self, sandbox: AppSandbox) -> None:
        helper = sandbox.write("values.py", "VALUE = 1\n")
        link = sandbox.app_dir / "linked_values.py"
        link.symlink_to(helper)
        self.assert_import_fails_without_the_link(sandbox, link, module="linked_values")

    def test_an_import_through_a_link_to_a_directory_without_the_file_fails(self, sandbox: AppSandbox) -> None:
        for name in ("old", "new"):
            (sandbox.app_dir / name).mkdir()
        sandbox.write("old/values.py", "VALUE = 1\n")
        link = sandbox.app_dir / "current"
        link.symlink_to(sandbox.app_dir / "old", target_is_directory=True)
        self.assert_import_fails_without_the_link(
            sandbox, link, module="current.values", new_target=sandbox.app_dir / "new"
        )

    def assert_import_fails_without_the_link(
        self, sandbox: AppSandbox, link: Path, *, module: str, new_target: Path | None = None
    ) -> None:
        source = f"import {sandbox.pkg_name}.{module} as values\n" + IMPORTS_FROM_PACKAGE.replace(
            "from PKG.shared import values\n", ""
        )
        main = sandbox.write("main.py", source)
        code = sandbox.track()
        sandbox.load(main, "MainApp")

        link.unlink()
        if new_target is not None:
            link.symlink_to(new_target, target_is_directory=True)
        self.refresh(code)

        with pytest.raises(ModuleNotFoundError):
            sandbox.load(main, "MainApp")

    def test_going_back_to_an_earlier_release_runs_its_helper(self, sandbox: AppSandbox, tmp_path: Path) -> None:
        """An app that names a second app directory finds it through the directory above, which must move too."""
        link = tmp_path / "current"
        for release in (1, 2):
            directory = tmp_path / f"release_{release}" / "other"
            write_app(directory, "rollback_helper.py", f"VALUE = {release}\n")
            write_app(directory, "main.py", "from other.rollback_helper import VALUE\n" + PLAIN_MAIN)
        code = sandbox.track()

        values: list[int] = []
        try:
            for release in (1, 2, 1):
                link.unlink(missing_ok=True)
                link.symlink_to(tmp_path / f"release_{release}", target_is_directory=True)
                values.append(self.load_main_from(sandbox, code, link / "other").VALUE)
        finally:
            for name in ("other", "other.rollback_helper"):
                sys.modules.pop(name, None)

        assert values == [1, 2, 1]

    def test_an_app_directory_moved_below_itself_loads_from_the_new_place(self, sandbox: AppSandbox) -> None:
        parent = sandbox.app_dir.parent / "extra"
        write_app(parent, "main.py", "VALUE = 1\n" + PLAIN_MAIN)
        write_app(parent / "v2", "main.py", "VALUE = 2\n" + PLAIN_MAIN)
        code = sandbox.track()

        values = [self.load_main_from(sandbox, code, directory).VALUE for directory in (parent, parent / "v2")]

        assert values == [1, 2]

    def test_a_path_the_user_put_on_sys_path_stays(
        self, sandbox: AppSandbox, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        own, extra = tmp_path / "own", tmp_path / "extra"
        for directory in (own, extra):
            write_app(directory, "main.py", "VALUE = 1\n" + PLAIN_MAIN)
        monkeypatch.syspath_prepend(str(own))
        code = sandbox.track()

        for directory in (own, extra):
            self.load_main_from(sandbox, code, directory)

        assert str(own) in sys.path

    def load_main_from(self, sandbox: AppSandbox, code: CodeGeneration, app_dir: Path) -> Any:
        """What a refresh does once the config's second app directory is ``app_dir``, then load its ``main.py``."""
        app_dir = app_dir.resolve()
        manifest = SimpleNamespace(app_dir=app_dir)
        config = SimpleNamespace(apps=SimpleNamespace(directory=sandbox.app_dir, manifests={"main": manifest}))
        code.add_roots(config)  # pyright: ignore[reportArgumentType]
        self.refresh(code)
        return sys.modules[
            load_app_class(
                app_dir,
                app_dir / "main.py",
                "MainApp",
                config=config,  # pyright: ignore[reportArgumentType]
            ).__module__
        ]

    def test_installed_code_inside_an_app_root_is_not_app_code(self) -> None:
        """An apps directory can hold the environment Hassette runs from, and evicting that would break it."""
        installed = Path(module_setup.__file__).resolve()

        assert not is_app_code(installed, [Path(installed.anchor)])


def test_clear_app_module_removes_the_module_and_its_record_together(sandbox: AppSandbox) -> None:
    module_path = sandbox.write("two.py", TWO_APPS_SOURCE, value=1)
    app_class = sandbox.load(module_path, "FirstApp")

    loader.clear_app_module(module_path, app_class.__module__)

    assert app_class.__module__ not in sys.modules
    assert module_path not in loader.APP_MODULES
