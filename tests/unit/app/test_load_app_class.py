"""How ``load_app_class`` imports and caches app modules, and how a ``CodeGeneration`` replaces them (spec 161, 190)."""

import logging
import os
import py_compile
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

import pytest

from hassette.app import loader, module_setup
from hassette.app.loader import (
    CodeGeneration,
    cached_class,
    cached_load_error,
    forget_failed_import,
    hash_app_files,
    is_app_code,
    load_app_class,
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
        """A generation following this sandbox, with its files hashed."""
        code = CodeGeneration()
        code.track(frozenset({self.app_dir.resolve()}))
        code.record_hashes(*code.read_disk())
        return code

    def runs(self) -> int:
        """How many times a module's top-level code ran: each run appends one ``x`` to the runs file."""
        return len(self.runs_file.read_text()) if self.runs_file.exists() else 0


@pytest.fixture
def sandbox(tmp_path: Path) -> Iterator[AppSandbox]:
    pkg_name, app_dir = new_unique_app_dir(tmp_path)
    config = make_test_config(data_dir=tmp_path, apps={"directory": app_dir})
    yield AppSandbox(app_dir=app_dir, pkg_name=pkg_name, runs_file=tmp_path / "runs.txt", config=config)
    clear_app_modules(under=app_dir)
    sys.modules.pop(pkg_name, None)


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
        """Files are hashed before the import, so a save landing in between is never taken for the loaded content."""
        module_path = sandbox.write("racy.py", TWO_APPS_SOURCE, value=1)
        code = sandbox.track()
        sandbox.write("racy.py", TWO_APPS_SOURCE, value=66)

        sandbox.load(module_path, "FirstApp")

        assert code.needs_swap(*code.read_disk())

    def test_a_swap_ignores_bytecode_for_a_same_size_edit_in_the_same_second(self, sandbox: AppSandbox) -> None:
        """The source loader trusts a .pyc whose recorded mtime and size match, so a swap deletes it first."""
        module_path = sandbox.write("same_size.py", TWO_APPS_SOURCE, value=1)
        stat = module_path.stat()
        code = sandbox.track()
        sandbox.load(module_path, "FirstApp")

        plant_stale_bytecode(sandbox, module_path, stat)
        code.swap()

        assert sys.modules[sandbox.load(module_path, "FirstApp").__module__].VALUE == 3

    def test_an_unloaded_file_edited_since_it_was_hashed_ignores_its_bytecode(self, sandbox: AppSandbox) -> None:
        """No swap evicts a file that isn't loaded, so noting its new content is what drops the .pyc."""
        module_path = sandbox.write("same_size.py", TWO_APPS_SOURCE, value=1)
        stat = module_path.stat()
        code = sandbox.track()

        plant_stale_bytecode(sandbox, module_path, stat)
        code.record_hashes(*code.read_disk())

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
            code.swap()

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
        code.swap()

        assert sandbox.load(main, "MainApp").VALUE == 2  # pyright: ignore[reportAttributeAccessIssue]

    @pytest.mark.parametrize("excluded", [".venv", "__pycache__", "node_modules"])
    def test_files_the_app_scan_skips_are_not_app_code(self, sandbox: AppSandbox, excluded: str) -> None:
        kept = sandbox.write("kept.py", "")
        (sandbox.app_dir / excluded).mkdir()
        sandbox.write(f"{excluded}/skipped.py", "")

        assert set(hash_app_files([sandbox.app_dir.resolve()])) == {kept.resolve()}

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

        def import_and_edit_first(roots: Iterable[Path]) -> loader.FileHashes:
            sandbox.load(module_path, "FirstApp")
            sandbox.write("late.py", TWO_APPS_SOURCE, value=2)
            return hash_app_files(roots)

        with patch.object(loader, "hash_app_files", import_and_edit_first):
            code.record_hashes(*code.read_disk())

        assert code.needs_swap(*code.read_disk())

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
