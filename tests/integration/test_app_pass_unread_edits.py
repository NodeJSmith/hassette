"""What Hassette says about files saved since it loaded them: which they are, and when each stops being listed."""

import asyncio
import os
from pathlib import Path

import pytest
from hassette_wire import ResourceStatus

import hassette.app.loader as loader
from hassette.app.loader import APP_CODE
from hassette.core.app_lifecycle.common import NEWER_CODE_NOTE, REJECTED_CONFIG_NOTE
from tests.support.app_pass import AppPassTestBase
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS


def unread() -> set[str]:
    """The names of the app files with edits that aren't loaded."""
    return {path.name for path in APP_CODE.unread_files()}


class TestUnreadAppFiles(AppPassTestBase):
    async def test_an_edited_helper_is_listed_until_it_is_loaded(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("unhelper")
        assert unread() == set()

        self.write_helper("VALUE = 2\n")
        assert unread() == {f"{self.helper}.py"}
        await self.handler.reload_app(manifest.app_key)
        assert unread() == {f"{self.helper}.py"}  # an app's own reload runs the loaded code

        await self.refresh()
        assert unread() == set()

    async def test_a_save_that_changes_nothing_is_not_listed(self) -> None:
        self.write_helper("VALUE = 1\n")
        await self.deploy("untouched")

        self.write_helper("VALUE = 1\n")
        os.utime(self.app_dir / f"{self.helper}.py", (1, 1))

        assert unread() == set()

    async def test_an_edit_put_back_is_no_longer_listed(self) -> None:
        self.write_helper("VALUE = 1\n")
        await self.deploy("unback")
        self.write_helper("VALUE = 2\n")
        assert unread() == {f"{self.helper}.py"}

        self.write_helper("VALUE = 1\n")

        assert unread() == set()

    async def test_the_fix_for_a_failed_import_is_listed_until_a_start_loads_it(self) -> None:
        self.write_helper("VALUE = oops\n")
        (manifest,) = await self.deploy("unfix")
        assert self.status(manifest) is ResourceStatus.FAILED
        assert unread() == set()

        self.write_helper("VALUE = 1\n")
        assert unread() == {f"{self.helper}.py"}
        await self.handler.start_app(manifest.app_key)

        assert unread() == set()

    async def test_a_deleted_file_is_listed_only_while_it_is_loaded(self) -> None:
        self.write_helper("VALUE = 1\n")
        await self.deploy("undeleted")
        spare = self.app_dir / "spare.py"
        spare.write_text("X = 1\n")
        await self.refresh()

        spare.unlink()
        (self.app_dir / f"{self.helper}.py").unlink()

        assert {path.name: saved for path, saved in APP_CODE.unread_files().items()} == {f"{self.helper}.py": None}

    async def test_a_file_deleted_from_under_its_link_is_listed(self) -> None:
        (self.app_dir / "target.py").write_text("VALUE = 1\n")
        (self.app_dir / f"{self.helper}.py").symlink_to("target.py")
        await self.deploy("unbroken")

        (self.app_dir / "target.py").unlink()

        assert {path.name: saved for path, saved in APP_CODE.unread_files().items()} == {"target.py": None}

    async def test_a_link_that_leads_back_to_itself_does_not_stop_other_edits(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("unloop")
        looped = self.app_dir / "looped.py"
        looped.write_text("X = 1\n")
        await self.refresh()

        looped.unlink()
        looped.symlink_to(looped.name)
        self.write_helper("VALUE = 2\n")
        await self.refresh()

        assert self.running(manifest).value() == 2

    async def test_a_link_pointed_at_another_file_is_listed(self) -> None:
        """Neither file changed, but the name an app imports now leads to the other one."""
        for value in (1, 2):
            (self.app_dir / f"v{value}.py").write_text(f"VALUE = {value}\n")
        link = self.app_dir / f"{self.helper}.py"
        link.symlink_to("v1.py")
        (manifest,) = await self.deploy("unlink")
        assert unread() == set()

        link.unlink()
        link.symlink_to("v2.py")
        assert unread() == {"v1.py", "v2.py"}

        await self.refresh()
        assert unread() == set()
        assert self.running(manifest).value() == 2

    async def test_a_link_whose_import_failed_loads_the_file_it_is_pointed_at(self) -> None:
        """The two files have one size and one save time, which is all Python's own bytecode check compares."""
        for name, source in (("bad.py", "VALUE = 1 // 0\n"), ("good.py", "VALUE = 1 // 1\n")):
            (self.app_dir / name).write_text(source)
            os.utime(self.app_dir / name, (1_800_000_000, 1_800_000_000))
        link = self.app_dir / f"{self.helper}.py"
        link.symlink_to("bad.py")
        (manifest,) = await self.deploy("unlinkfail")
        assert self.status(manifest) is ResourceStatus.FAILED

        link.unlink()
        link.symlink_to("good.py")
        await self.refresh()

        assert self.running(manifest).value() == 1

    async def test_only_a_file_whose_time_changed_is_read_again(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.write_helper("VALUE = 1\n")
        await self.deploy("unstat")
        APP_CODE.unread_files()
        read: list[str] = []
        real = loader.hash_file

        def counted(path: Path) -> str:
            read.append(path.name)
            return real(path)

        monkeypatch.setattr(loader, "hash_file", counted)
        APP_CODE.unread_files()
        assert read == []

        self.write_helper("VALUE = 22\n")
        APP_CODE.unread_files()
        APP_CODE.unread_files()
        assert read == [f"{self.helper}.py"]

    @pytest.mark.parametrize(
        ("error", "loaded_file_listed"),
        [
            pytest.param(PermissionError("denied"), False, id="unreadable"),
            pytest.param(FileNotFoundError("gone"), True, id="deleted-during-the-look"),
        ],
    )
    async def test_a_file_that_cannot_be_opened_does_not_stop_the_look(
        self, monkeypatch: pytest.MonkeyPatch, error: OSError, loaded_file_listed: bool
    ) -> None:
        self.write_helper("VALUE = 1\n")
        await self.deploy("unopened")
        spare = self.app_dir / "spare.py"
        spare.write_text("X = 1\n")
        await self.refresh()
        assert unread() == set()  # so only the two files edited next are opened again
        spare.write_text("X = 22\n")
        self.write_helper("VALUE = 22\n")

        def fail(_path: Path) -> str:
            raise error

        monkeypatch.setattr(loader, "hash_file", fail)

        assert unread() == ({f"{self.helper}.py"} if loaded_file_listed else set())

    def test_nothing_is_listed_before_any_app_code_was_read(self) -> None:
        assert loader.CodeGeneration().unread_files() == {}

    async def test_loading_an_edit_no_app_uses_is_announced(self) -> None:
        """Otherwise a page open on the list would keep showing a file that has been loaded."""
        self.write_helper("VALUE = 1\n")
        await self.deploy("unannounced")
        (self.app_dir / "spare.py").write_text("X = 1\n")
        done = await self.next_load_completed()

        await self.refresh()

        await asyncio.wait_for(done.wait(), HANG_GUARD_TIMEOUT_SECONDS)
        assert unread() == set()


class TestUnreadConfigNote(AppPassTestBase):
    async def test_a_start_or_reload_says_the_config_has_edits_it_did_not_read(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("unconfig")
        self.write_toml(manifest, only_apps=(manifest.app_key,))
        bump(self.toml_file)

        (outcome,) = await self.handler.reload_app(manifest.app_key)

        assert outcome.reason is not None
        assert self.toml_file.name in outcome.reason
        assert "Reload changed" in outcome.reason

        await self.refresh()
        (outcome,) = await self.handler.reload_app(manifest.app_key)
        assert outcome.reason is None

    async def test_a_rejected_edit_is_reported_as_one(self) -> None:
        """Reload changed would only reject it again, so the note doesn't suggest that."""
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("unrejected")
        self.toml_file.write_text("not toml")
        bump(self.toml_file)
        await self.refresh()

        (outcome,) = await self.handler.reload_app(manifest.app_key)

        assert outcome.reason == REJECTED_CONFIG_NOTE

    async def test_it_comes_with_the_note_about_newer_code(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("unboth")
        self.write_helper("VALUE = 2\n")
        bump(self.toml_file)

        (outcome,) = await self.handler.reload_app(manifest.app_key)

        assert outcome.reason is not None
        assert outcome.reason.startswith(f"{NEWER_CODE_NOTE}; ")
        assert self.toml_file.name in outcome.reason


def bump(path: Path) -> None:
    """Give ``path`` a modification time it can't have had, however fast the test runs."""
    os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 5))
