"""What asks for a pass: the real file watcher, and Home Assistant's first connection (the bootstrap release)."""

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING

import pytest
from hassette_wire import ResourceStatus

from hassette.config.classes import AppManifest
from hassette.core.app_lifecycle.bootstrap_coordinator import AppBootstrapCoordinator
from hassette.exceptions import AppBootstrapNotReleasedError
from hassette.testing import HassetteHarness
from hassette.testing._harness_support import wait_for
from tests.support.app_pass import AppPassTestBase, edited
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from hassette.config import HassetteConfig


class TestRealWatcher(AppPassTestBase):
    """Saves seen by the real ``FileWatcherService`` end with every app on what the files finally hold.

    The watcher may split a burst over several events, which costs extra passes. The end state is the same.
    """

    @pytest.fixture
    async def pass_harness(
        self,
        hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
        test_config_with_temp_path: "HassetteConfig",
    ) -> AsyncIterator[HassetteHarness]:
        async with hassette_harness(test_config_with_temp_path).with_file_watcher() as harness:
            yield harness

    async def wait_for_value(self, manifest: AppManifest, value: int) -> None:
        def runs_value() -> bool:
            app = self.handler.get(manifest.app_key)
            return app is not None and app.status is ResourceStatus.RUNNING and app.value() == value  # pyright: ignore[reportAttributeAccessIssue]

        await wait_for(runs_value, timeout=HANG_GUARD_TIMEOUT_SECONDS, desc=f"{manifest.app_key} at {value}")

    async def deploy_and_run(self, *suffixes: str) -> list[AppManifest]:
        """Deploy, and return once each app runs."""
        self.write_helper("VALUE = 1\n")
        manifests = await self.deploy(*suffixes)
        for manifest in manifests:
            await self.wait_for_value(manifest, 1)
        return manifests

    async def test_a_burst_of_saves_ends_on_the_final_files(self) -> None:
        manifests = await self.deploy_and_run("pwfirst", "pwsecond")

        for revision in range(2, 8):
            self.write_helper(f"VALUE = {revision}\n")

        for manifest in manifests:
            await self.wait_for_value(manifest, 7)

    async def test_a_helper_replaced_by_a_rename_is_a_change(self) -> None:
        """Many editors save by writing another file and renaming it over the original."""
        (manifest,) = await self.deploy_and_run("pwrename")

        replacement = self.app_dir / f"{self.helper}.tmp"
        replacement.write_text("VALUE = 2\n")
        replacement.rename(self.app_dir / f"{self.helper}.py")

        await self.wait_for_value(manifest, 2)


class TestBeforeRelease(AppPassTestBase):
    """Until Home Assistant has connected once, a pass can stop apps and re-read the config but starts nothing."""

    connected: asyncio.Event
    """Set to stand in for Home Assistant's first connection."""

    starting: "asyncio.Task[HassetteHarness]"

    @pytest.fixture
    async def pass_harness(
        self,
        hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
        test_config_with_temp_path: "HassetteConfig",
        monkeypatch: pytest.MonkeyPatch,
    ) -> AsyncIterator[HassetteHarness]:
        self.connected = asyncio.Event()
        release = AppBootstrapCoordinator._await_initial_state_capability

        async def held_release(coordinator: AppBootstrapCoordinator) -> None:
            await self.connected.wait()
            await release(coordinator)

        monkeypatch.setattr(AppBootstrapCoordinator, "_await_initial_state_capability", held_release)
        harness = hassette_harness(test_config_with_temp_path)
        self.starting = asyncio.create_task(harness.start())
        try:
            await wait_for(
                lambda: harness._hassette is not None and harness.hassette.app_handler.is_ready(),
                timeout=HANG_GUARD_TIMEOUT_SECONDS,
                desc="the app handler to run passes",
            )
            yield harness
        finally:
            await self.release()
            await harness.stop()

    async def release(self) -> None:
        """Let Home Assistant connect, and return once the bootstrap pass has ended."""
        self.connected.set()
        await asyncio.wait_for(asyncio.shield(self.starting), HANG_GUARD_TIMEOUT_SECONDS)

    async def test_a_refresh_shows_the_new_config_and_starts_nothing(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("prefresh")

        assert manifest.app_key in self.handler.registry.manifests
        assert self.status(manifest) is None

        await self.release()
        assert self.status(manifest) is ResourceStatus.RUNNING

    async def test_a_hand_stop_holds_through_the_release(self) -> None:
        self.write_helper("VALUE = 1\n")
        stopped, other = await self.deploy("prestop", "preother")

        await asyncio.wait_for(self.handler.stop_app(stopped.app_key), HANG_GUARD_TIMEOUT_SECONDS)
        await self.release()

        assert self.status(stopped) is None
        assert self.status(other) is ResourceStatus.RUNNING

    @pytest.mark.parametrize("edit_again", [False, True])
    async def test_an_app_the_filter_no_longer_blocks_starts_at_the_release(self, edit_again: bool) -> None:
        self.write_helper("VALUE = 1\n")
        blocked, kept = await self.deploy("preblocked", "prekept")
        self.write_toml(blocked, kept, only_apps=(kept.app_key,))
        await self.refresh()
        assert self.handler.registry.is_blocked(blocked.app_key)

        self.write_toml(blocked, kept)
        await self.refresh()
        if edit_again:
            self.write_toml(blocked, edited(kept, app_config={"instance_name": kept.app_key, "speed": 5}))
            await self.refresh()
        await self.release()

        assert self.status(blocked) is ResourceStatus.RUNNING
        assert self.status(kept) is ResourceStatus.RUNNING

    @pytest.mark.parametrize("action", ["start_app", "reload_app"])
    async def test_a_start_or_reload_is_refused(self, action: str) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("prestart")

        with pytest.raises(AppBootstrapNotReleasedError):
            await getattr(self.handler, action)(manifest.app_key)

    async def test_reload_all_is_refused(self) -> None:
        with pytest.raises(AppBootstrapNotReleasedError):
            await self.handler.reload_all()

    async def test_the_release_reads_the_config_and_files_again(self) -> None:
        """No event is sent for the edits, so only the release pass can pick them up."""
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("preread")

        self.write_helper("VALUE = 2\n")
        self.write_toml(edited(manifest, app_config={"instance_name": manifest.app_key, "speed": 5}))
        await self.release()

        app = self.running(manifest)
        assert app.value() == 2
        assert app.app_config.model_extra["speed"] == 5

    async def test_an_invalid_config_at_release_starts_apps_on_the_loaded_one(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("preinvalid")

        self.toml_file.write_text("[hassette\nnot toml")
        await self.release()

        assert self.status(manifest) is ResourceStatus.RUNNING
