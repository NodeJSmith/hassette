"""Which apps a code edit restarts, what it logs, and Reload changed, which does the same by hand."""

import asyncio
import logging
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from hassette_wire import ResourceStatus

from hassette.app.loader import APP_CODE
from hassette.config.classes import AppManifest
from hassette.exceptions import AppActionFromHookError, ReloadConfigInvalidError
from hassette.schemas.app_outcomes import AppReload, OutcomeResult
from hassette.utils.exception_utils import unwrap_failure
from tests.support.app_pass import PLAIN_APP, AppPassTestBase, edited, new_helper_name
from tests.support.app_registry_helpers import seed_failed
from tests.support.app_staging_helpers import clear_app_modules
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS, create_app_manifest, write_app, write_app_toml

RELOADS_CHANGED_IN_HOOK = """
from hassette import App


class {class_name}(App):
    async def on_initialize(self) -> None:
        await self.hassette.app_handler.reload_changed()
"""

EDITS_ON_STOP = """
from pathlib import Path

from hassette import App
from {helper} import VALUE


class {class_name}(App):
    def value(self) -> int:
        return VALUE

    async def on_shutdown(self) -> None:
        edit = Path(__file__).with_name("{helper}.edit")
        if edit.exists():
            edit.rename(edit.with_suffix(".py"))
"""


class SelectiveReloadBase(AppPassTestBase):
    @pytest.fixture(autouse=True)
    def second_helper(self) -> None:
        self.other_helper = new_helper_name()

    def write_other_helper(self, source: str) -> None:
        write_app(self.app_dir, f"{self.other_helper}.py", source)

    async def deploy_two(self, first: str, second: str) -> list[AppManifest]:
        """Two apps that share no file: the first imports the helper, and the second the other helper."""
        self.write_helper("VALUE = 1\n")
        self.write_other_helper("VALUE = 1\n")
        return await self.deploy(first, second, helpers={second: self.other_helper})


class TestWhatAnEditRestarts(SelectiveReloadBase):
    async def test_only_the_apps_that_import_the_file(self) -> None:
        importer, other = await self.deploy_two("simporter", "sother")
        before = self.running(other)

        self.write_helper("VALUE = 2\n")
        await self.refresh()

        assert self.running(importer).value() == 2
        assert self.running(other) is before

    async def test_an_app_that_imports_it_through_another_file(self) -> None:
        base = new_helper_name()
        write_app(self.app_dir, f"{base}.py", "VALUE = 1\n")
        importer, other = await self.deploy_two("sdeep", "sdeepother")
        self.write_helper(f"from {base} import VALUE\n")
        await self.refresh()
        before = self.running(other)

        write_app(self.app_dir, f"{base}.py", "VALUE = 7\n")
        await self.refresh()

        assert self.running(importer).value() == 7
        assert self.running(other) is before

    async def test_a_working_app_is_left_alone_while_another_is_broken(self) -> None:
        broken, sound = await self.deploy_two("sbroken", "ssound")
        self.write_helper("def broken(:\n")
        await self.refresh()
        assert self.status(broken) is ResourceStatus.FAILED
        before = self.running(sound)

        self.write_helper("def still_broken(:\n")
        await self.refresh()
        assert self.running(sound) is before

        self.write_helper("VALUE = 5\n")
        await self.refresh()
        assert self.running(broken).value() == 5
        assert self.running(sound) is before

    async def test_a_failed_app_is_not_retried_for_a_file_it_does_not_import(self) -> None:
        self.write_other_helper("VALUE = 1\n")
        failed, _ = await self.deploy("sfailed", "sfailother", helpers={"sfailother": self.other_helper})
        error = self.handler.registry.get_instances(failed.app_key)[failed.app_key].error

        self.write_other_helper("VALUE = 2\n")
        await self.refresh()

        assert self.handler.registry.get_instances(failed.app_key)[failed.app_key].error is error

    async def test_a_hand_stopped_app_starts_on_the_edit_it_slept_through(self) -> None:
        stopped, _ = await self.deploy_two("sslept", "ssleptother")
        await self.handler.stop_app(stopped.app_key)

        self.write_helper("VALUE = 2\n")
        await self.refresh()
        assert self.status(stopped) is None
        await self.handler.start_app(stopped.app_key)

        assert self.running(stopped).value() == 2

    async def test_a_file_saved_while_apps_stop_is_picked_up_by_the_next_refresh(self) -> None:
        """The other app isn't part of the first refresh, so nothing but the next one can notice its edit."""
        self.write_helper("VALUE = 1\n")
        self.write_other_helper("VALUE = oops\n")
        stopping, failed = await self.deploy(
            "sstopping", "swaiting", source=EDITS_ON_STOP, helpers={"swaiting": self.other_helper}
        )
        assert self.status(failed) is ResourceStatus.FAILED
        self.write_source(
            stopping, EDITS_ON_STOP.replace('with_name("{helper}.edit")', f'with_name("{self.other_helper}.edit")')
        )
        await self.refresh()

        write_app(self.app_dir, f"{self.other_helper}.edit", "VALUE = 9\n")
        self.write_helper("VALUE = 2\n")
        await self.refresh()
        assert not (self.app_dir / f"{self.other_helper}.edit").exists(), "Precondition: the stop saved the file"
        assert self.status(failed) is ResourceStatus.FAILED
        await self.refresh()

        assert self.running(failed).value() == 9

    async def test_a_reload_by_name_mentions_newer_code_only_for_the_apps_it_affects(self) -> None:
        importer, other = await self.deploy_two("snote", "snoteother")

        self.write_helper("VALUE = 2\n")
        (affected,) = await self.handler.reload_app(importer.app_key)
        (unaffected,) = await self.handler.reload_app(other.app_key)

        assert "newer app code is on disk" in (affected.reason or "")
        assert unaffected.reason is None


class TestWhatIsLogged(SelectiveReloadBase):
    async def logged_by_refresh(self, caplog: pytest.LogCaptureFixture) -> str:
        caplog.clear()
        with caplog.at_level(logging.INFO):
            await self.refresh()
        return caplog.text

    async def test_the_changed_file_is_named_with_the_apps_it_restarted(self, caplog: pytest.LogCaptureFixture) -> None:
        importer, other = await self.deploy_two("slog", "slogother")

        self.write_helper("VALUE = 2\n")
        text = await self.logged_by_refresh(caplog)

        assert f"Updated apps (app code changed: {self.helper}.py): restarted {importer.app_key}\n" in text
        assert other.app_key not in text
        assert "no app restarted" not in text

    async def test_a_changed_file_no_app_uses_is_named_once(self, caplog: pytest.LogCaptureFixture) -> None:
        await self.deploy_two("sunused", "sunusedother")

        write_app(self.app_dir, "scratch.py", "X = 1\n")
        text = await self.logged_by_refresh(caplog)
        assert "no app restarted for them: scratch.py" in text
        assert "Updated apps" not in text

        assert "scratch.py" not in await self.logged_by_refresh(caplog)

    async def test_many_changed_files_are_counted(self, caplog: pytest.LogCaptureFixture) -> None:
        await self.deploy_two("smany", "smanyother")

        for index in range(7):
            write_app(self.app_dir, f"scratch_{index}.py", "X = 1\n")
        text = await self.logged_by_refresh(caplog)

        assert "scratch_4.py, and 2 more" in text
        assert "scratch_5.py" not in text


class TestReloadChanged(SelectiveReloadBase):
    async def reload_changed(self) -> dict[str, AppReload]:
        reloads = await asyncio.wait_for(self.handler.reload_changed(), HANG_GUARD_TIMEOUT_SECONDS)
        return {reload.app_key: reload for reload in reloads}

    async def test_it_restarts_and_lists_only_the_affected_apps(self, caplog: pytest.LogCaptureFixture) -> None:
        importer, other = await self.deploy_two("cimporter", "cother")
        before = self.running(other)

        self.write_helper("VALUE = 2\n")
        with caplog.at_level(logging.INFO):
            reloads = await self.reload_changed()

        assert f"(reload changed, app code changed: {self.helper}.py)" in caplog.text
        assert set(reloads) == {importer.app_key}
        assert reloads[importer.app_key].result is OutcomeResult.SUCCEEDED
        assert self.running(importer).value() == 2
        assert self.running(other) is before

    async def test_nothing_changed_restarts_nothing(self) -> None:
        manifest, _ = await self.deploy_two("csame", "csameother")
        before = self.running(manifest)

        assert await self.reload_changed() == {}
        assert self.running(manifest) is before

    async def test_a_config_edit_restarts_the_app_it_is_for(self) -> None:
        touched, other = await self.deploy_two("cconfig", "cconfigother")

        self.write_toml(edited(touched, app_config={"instance_name": touched.app_key, "x": 1}), other)

        assert set(await self.reload_changed()) == {touched.app_key}

    async def test_an_invalid_config_reloads_nothing(self) -> None:
        manifest, _ = await self.deploy_two("cinvalid", "cinvalidother")
        before = self.running(manifest)

        self.write_helper("VALUE = 2\n")
        self.toml_file.write_text("[hassette\nnot toml")
        with pytest.raises(ReloadConfigInvalidError):
            await self.reload_changed()

        assert self.running(manifest) is before

    async def test_a_reload_of_every_app_waiting_with_it_serves_both(self) -> None:
        first, second = await self.deploy_two("cboth", "cbothother")

        every, changed = await asyncio.wait_for(
            asyncio.gather(self.handler.reload_all(), self.handler.reload_changed()), HANG_GUARD_TIMEOUT_SECONDS
        )

        assert {reload.app_key for reload in every} == {first.app_key, second.app_key}
        assert changed == every

    async def test_an_instance_that_needs_a_restart_is_refused_when_its_code_changed(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        flagged, _ = await self.deploy_two("cflagged", "cflaggedother")
        await self.handler.stop_app(flagged.app_key)
        await self.handler.start_app(flagged.app_key)
        # seed_failed() drops the running instance from the registry, so the handler won't shut it down later.
        await self.running(flagged).shutdown()
        seed_failed(self.handler.registry, flagged.app_key, flagged.app_key, needs_restart="left work running")

        self.write_helper("VALUE = 2\n")
        reloads = await self.reload_changed()

        assert reloads[flagged.app_key].result is OutcomeResult.REFUSED
        assert "Not starting" not in caplog.text, "the result already says so"

    async def test_a_lifecycle_hook_cannot_ask_for_it(self) -> None:
        (manifest,) = await self.deploy("chook", source=RELOADS_CHANGED_IN_HOOK)

        entry = self.handler.registry.get_instances(manifest.app_key)[manifest.app_key]
        assert entry.error is not None
        assert isinstance(unwrap_failure(entry.error), AppActionFromHookError)


class TestReloadAllIgnoresTheGraph(SelectiveReloadBase):
    async def test_it_loads_a_file_imported_by_a_computed_name(self) -> None:
        """The way out for what the graph can't see: an edit to such a file restarts nothing by itself."""
        source = PLAIN_APP.replace(
            "from {helper} import VALUE", "import importlib\nVALUE = importlib.import_module('{helper}').VALUE"
        )
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("ahidden", source=source)

        self.write_helper("VALUE = 2\n")
        await self.refresh()
        assert self.running(manifest).value() == 1
        await asyncio.wait_for(self.handler.reload_all(), HANG_GUARD_TIMEOUT_SECONDS)

        assert self.running(manifest).value() == 2

    async def test_it_retries_an_app_whose_file_is_missing(self) -> None:
        (manifest,) = await self.deploy("amissing", source="X = 1\n")
        manifest.full_path.unlink()
        await self.refresh()
        app_file = manifest.full_path.resolve()
        before = APP_CODE.version_for(app_file)

        reloads = await asyncio.wait_for(self.handler.reload_all(), HANG_GUARD_TIMEOUT_SECONDS)

        assert [reload.app_key for reload in reloads] == [manifest.app_key]
        assert APP_CODE.version_for(app_file) > before


class TestAppsDirectoryBehindALink(AppPassTestBase):
    """A deploy that keeps each release in its own directory and points a link at the current one."""

    @pytest.fixture(autouse=True)
    def restore_import_state(self, setup: None, tmp_path: Path) -> Iterator[None]:
        self.link = tmp_path / "current"
        self.releases_dir = tmp_path
        search_path = sys.path.copy()
        yield
        sys.path[:] = search_path
        clear_app_modules(under=tmp_path)
        # The apps package lists every release directory, and the next test's app has the same file name.
        sys.modules.pop(self.app_dir.name, None)

    async def deploy_release(self, value: int) -> AppManifest:
        """Write a release whose app and helper both hold ``value``, and point the link at it."""
        directory = self.releases_dir / f"release_{value}" / self.app_dir.name
        write_app(directory, f"{self.helper}.py", f"VALUE = {value}\n")
        self.link.unlink(missing_ok=True)
        self.link.symlink_to(directory.parent, target_is_directory=True)
        manifest = create_app_manifest("linkedrelease", self.link / self.app_dir.name)
        self.write_source(manifest, PLAIN_APP + f"\n    RELEASE = {value}\n")
        write_app_toml(self.toml_file, app_dir=self.link / self.app_dir.name, apps=[manifest])
        return manifest

    @pytest.mark.parametrize("reload", ["reload_changed", "reload_all"])
    async def test_a_reload_runs_the_new_release_while_the_old_one_is_kept(
        self, reload: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        await self.deploy_release(1)
        await self.refresh()

        manifest = await self.deploy_release(2)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            await getattr(self.handler, reload)()

        app = self.running(manifest)
        assert (app.RELEASE, app.value()) == (2, 2)
        assert "no app restarted" not in caplog.text

    async def test_going_back_to_the_old_release_runs_it_again(self) -> None:
        for value in (1, 2, 1):
            manifest = await self.deploy_release(value)
            await self.refresh()

        app = self.running(manifest)
        assert (app.RELEASE, app.value()) == (1, 1)
