"""Reload all: a refresh made by hand that restarts every app on newly imported code and reports each one."""

import asyncio

import pytest
from hassette_wire import ResourceStatus

from hassette.exceptions import AppActionFromHookError, ReloadConfigInvalidError
from hassette.schemas.app_outcomes import AppReload, OutcomeResult
from hassette.utils.exception_utils import unwrap_failure
from tests.support.app_pass import AppPassTestBase, edited, new_helper_name
from tests.support.app_registry_helpers import seed_failed
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS, create_app_manifest, write_app

RELOADS_ALL_IN_HOOK = """
from hassette import App


class {class_name}(App):
    async def on_initialize(self) -> None:
        await self.hassette.app_handler.reload_all()
"""


class TestReloadAll(AppPassTestBase):
    async def reload_all(self) -> dict[str, AppReload]:
        reloads = await asyncio.wait_for(self.handler.reload_all(), HANG_GUARD_TIMEOUT_SECONDS)
        assert [reload.app_key for reload in reloads] == sorted(reload.app_key for reload in reloads)
        return {reload.app_key: reload for reload in reloads}

    async def test_it_loads_a_helper_edit_into_every_app(self) -> None:
        self.write_helper("VALUE = 1\n")
        first, second = await self.deploy("rfirst", "rsecond")

        self.write_helper("VALUE = 2\n")
        reloads = await self.reload_all()

        assert self.running(first).value() == 2
        assert self.running(second).value() == 2
        assert set(reloads) == {first.app_key, second.app_key}
        for reload in reloads.values():
            assert (reload.action, reload.result) == ("reload", OutcomeResult.SUCCEEDED)
            assert [outcome.reason for outcome in reload.outcomes] == [None]

    async def test_it_restarts_apps_when_no_file_changed(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("rsame")
        before = self.running(manifest)

        await self.reload_all()

        assert self.running(manifest) is not before
        assert type(self.running(manifest)) is not type(before)

    async def test_a_broken_helper_fails_only_its_importers_and_names_the_line(self) -> None:
        sound_helper = new_helper_name()
        self.write_helper("VALUE = 1\n")
        write_app(self.app_dir, f"{sound_helper}.py", "VALUE = 1\n")
        broken, sound = await self.deploy("rbroken", "rsound", helpers={"rsound": sound_helper})

        self.write_helper("VALUE = 2\ndef broken(:\n")
        write_app(self.app_dir, f"{sound_helper}.py", "VALUE = 2\n")
        reloads = await self.reload_all()

        assert self.running(sound).value() == 2
        assert reloads[sound.app_key].result is OutcomeResult.SUCCEEDED
        assert self.status(broken) is ResourceStatus.FAILED
        (outcome,) = reloads[broken.app_key].outcomes
        assert outcome.result is OutcomeResult.FAILED
        assert outcome.reason is not None
        assert f"{self.helper}.py, line 2" in outcome.reason

    async def test_a_helper_that_raises_on_import_fails_its_importer_and_a_fix_recovers_it(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("rraises")

        self.write_helper("raise RuntimeError('no such device')\n")
        failed = (await self.reload_all())[manifest.app_key]
        assert failed.result is OutcomeResult.FAILED
        assert "no such device" in (failed.outcomes[0].reason or "")

        self.write_helper("VALUE = 3\n")
        assert (await self.reload_all())[manifest.app_key].result is OutcomeResult.SUCCEEDED
        assert self.running(manifest).value() == 3

    async def test_an_app_stopped_by_hand_stays_stopped_and_is_not_listed(self) -> None:
        self.write_helper("VALUE = 1\n")
        stopped, running = await self.deploy("rstopped", "rrunning")
        await self.handler.stop_app(stopped.app_key)

        self.write_helper("VALUE = 2\n")
        reloads = await self.reload_all()

        assert set(reloads) == {running.app_key}
        assert self.handler.get(stopped.app_key) is None

        await self.handler.start_app(stopped.app_key)
        assert self.running(stopped).value() == 2

    async def test_config_edits_start_and_stop_apps(self) -> None:
        self.write_helper("VALUE = 1\n")
        kept, disabled = await self.deploy("rkept", "rdisabled")
        added = create_app_manifest("radded", self.app_dir)
        self.write_source(added)

        self.write_toml(kept, edited(disabled, enabled=False), added)
        reloads = await self.reload_all()

        assert {key: reload.action for key, reload in reloads.items()} == {
            kept.app_key: "reload",
            disabled.app_key: "stop",
            added.app_key: "start",
        }
        assert self.running(added).value() == 1
        assert self.handler.get(disabled.app_key) is None

    async def test_an_invalid_config_reloads_nothing_and_hides_the_rejected_value(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("rinvalid")
        before = self.running(manifest)

        self.write_helper("VALUE = 2\n")
        self.toml_file.write_text(self.toml_file.read_text() + "\n[hassette.web_api]\nport = 'hunter2'\n")
        with pytest.raises(ReloadConfigInvalidError) as raised:
            await self.reload_all()

        assert "web_api.port" in str(raised.value)
        assert "hunter2" not in str(raised.value)
        assert self.running(manifest) is before
        assert before.value() == 1

        self.write_toml(manifest)
        await self.reload_all()
        assert self.running(manifest).value() == 2

    async def test_an_invalid_app_entry_names_the_app_and_logs_no_value(self, caplog: pytest.LogCaptureFixture) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("rbadentry")

        header = f"[hassette.apps.{manifest.app_key}]\n"
        toml = self.toml_file.read_text()
        assert header in toml
        self.toml_file.write_text(toml.replace(header, f"{header}description = '''hunter2\nhunter2'''\n"))
        with pytest.raises(ReloadConfigInvalidError) as raised:
            await self.reload_all()

        assert "description" in str(raised.value)
        assert manifest.app_key in str(raised.value)
        assert "hunter2" not in str(raised.value)
        assert "hunter2" not in caplog.text

    async def test_an_instance_that_needs_a_restart_is_refused_every_time(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        self.write_helper("VALUE = 1\n")
        flagged, sound = await self.deploy("rflagged", "rfine", helpers={"rflagged": "helper_that_does_not_exist"})
        seed_failed(self.handler.registry, flagged.app_key, flagged.app_key, needs_restart="left work running")

        for _ in range(2):
            reloads = await self.reload_all()
            assert (reloads[flagged.app_key].action, reloads[flagged.app_key].result) == (
                "reload",
                OutcomeResult.REFUSED,
            )
            assert reloads[sound.app_key].result is OutcomeResult.SUCCEEDED
        assert "Not starting" not in caplog.text  # the result already says so

    @pytest.mark.parametrize("disable", [True, False], ids=["disabled", "removed"])
    async def test_an_instance_that_needs_a_restart_is_refused_once_the_config_stops_running_it(
        self, disable: bool
    ) -> None:
        self.write_helper("VALUE = 1\n")
        flagged, sound = await self.deploy("rgone", "rstays", helpers={"rgone": "helper_that_does_not_exist"})
        seed_failed(self.handler.registry, flagged.app_key, flagged.app_key, needs_restart="left work running")
        self.write_toml(sound, *([edited(flagged, enabled=False)] if disable else []))

        for _ in range(2):
            reloads = await self.reload_all()
            assert (reloads[flagged.app_key].action, reloads[flagged.app_key].result) == (
                "reload",
                OutcomeResult.REFUSED,
            )
            assert reloads[sound.app_key].result is OutcomeResult.SUCCEEDED

    async def test_an_instance_that_needs_a_restart_is_left_out_once_stopped_by_hand(self) -> None:
        self.write_helper("VALUE = 1\n")
        flagged, sound = await self.deploy("rhand", "rrest", helpers={"rhand": "helper_that_does_not_exist"})
        seed_failed(self.handler.registry, flagged.app_key, flagged.app_key, needs_restart="left work running")
        await self.handler.stop_app(flagged.app_key)

        assert set(await self.reload_all()) == {sound.app_key}

    async def test_requests_waiting_together_share_one_reload(self) -> None:
        self.write_helper("VALUE = 1\n")
        await self.deploy("rshared")

        first, second = await asyncio.wait_for(
            asyncio.gather(self.handler.reload_all(), self.handler.reload_all()), HANG_GUARD_TIMEOUT_SECONDS
        )

        assert first is second

    async def test_an_app_action_queued_alongside_is_served_on_the_new_code(self) -> None:
        self.write_helper("VALUE = 1\n")
        stopped, _ = await self.deploy("rqueued", "rother")
        await self.handler.stop_app(stopped.app_key)

        self.write_helper("VALUE = 2\n")
        reloads, started = await asyncio.wait_for(
            asyncio.gather(self.handler.reload_all(), self.handler.start_app(stopped.app_key)),
            HANG_GUARD_TIMEOUT_SECONDS,
        )

        assert self.running(stopped).value() == 2
        assert [outcome.reason for outcome in started] == [None]
        assert {reload.app_key: reload.action for reload in reloads}[stopped.app_key] == "start"

    async def test_a_lifecycle_hook_cannot_ask_for_it(self) -> None:
        (manifest,) = await self.deploy("rhook", source=RELOADS_ALL_IN_HOOK)

        assert self.status(manifest) is ResourceStatus.FAILED
        entry = self.handler.registry.get_instances(manifest.app_key)[manifest.app_key]
        assert entry.error is not None
        assert isinstance(unwrap_failure(entry.error), AppActionFromHookError)

    async def test_the_code_edit_is_not_applied_a_second_time_by_the_watcher(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("ronce")
        self.write_helper("VALUE = 2\n")
        await self.reload_all()
        after = self.running(manifest)

        await self.refresh()

        assert self.running(manifest) is after
