"""What a pass changes: code, config and what the user asked for by hand, on real app files and TOML."""

import asyncio
import logging
import os
import sys
from collections.abc import Collection
from pathlib import Path

import pytest
from hassette_wire import ResourceStatus

from hassette.app import loader, module_setup
from hassette.app.loader import APP_CODE
from hassette.config.classes import AppManifest
from hassette.core.app_lifecycle.common import ALREADY_RUNNING_REASON, LEFT_STOPPED_REASON, NEWER_CODE_NOTE
from hassette.events import AnyEvent
from hassette.exceptions import AppBlockedError, AppRemovedError
from hassette.schemas.app_outcomes import OutcomeResult
from hassette.types import Topic
from tests.support import app_pass_probe as probe
from tests.support.app_pass import PLAIN_APP, AppPassTestBase, edited, new_helper_name
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS, create_app_manifest, write_app

STATEFUL_APP = """
from hassette import App
import {helper}


class {class_name}(App):
    def bump(self) -> None:
        {helper}.COUNTER += 1

    def counter(self) -> int:
        return {helper}.COUNTER
"""

LOGGING_APP = """
from hassette import App
from tests.support.app_pass_probe import LOG


class {class_name}(App):
    async def on_initialize(self) -> None:
        LOG.append(f"start {{self.instance_name}}")

    async def on_shutdown(self) -> None:
        LOG.append(f"stop {{self.instance_name}}")
"""


class TestCodeChanges(AppPassTestBase):
    async def test_a_helper_edit_reaches_every_app_that_imports_it(self) -> None:
        self.write_helper("VALUE = 1\n")
        first, second = await self.deploy("pfirst", "psecond")

        self.write_helper("VALUE = 2\n")
        await self.refresh()

        assert self.running(first).value() == 2
        assert self.running(second).value() == 2

    async def test_an_edit_to_one_app_restarts_only_it(self) -> None:
        self.write_helper("VALUE = 1\n")
        touched, other = await self.deploy("ptouched", "pother")
        before = self.running(other)

        self.write_source(touched, PLAIN_APP + "\n    EDITED = True\n")
        await self.refresh()

        assert self.running(touched).EDITED
        assert self.running(other) is before

    async def test_apps_share_one_copy_of_a_module_after_a_swap(self) -> None:
        self.write_helper("COUNTER = 0\n")
        first, second = await self.deploy("pshare", "pshared", source=STATEFUL_APP)

        self.write_helper("COUNTER = 10\n")
        await self.refresh()
        self.running(first).bump()

        assert self.running(second).counter() == 11

    async def test_an_unchanged_helper_keeps_its_module_state(self) -> None:
        """Only affected files are loaded again, so a restarted app shares the helper with the ones left running."""
        self.write_helper("COUNTER = 0\n")
        edited_app, other = await self.deploy("pcounter", "pcounterb", source=STATEFUL_APP)
        self.running(edited_app).bump()

        self.write_source(edited_app, STATEFUL_APP + "\n")
        await self.refresh()

        assert self.running(edited_app).counter() == 1
        self.running(edited_app).bump()
        assert self.running(other).counter() == 2

    async def test_a_save_that_changes_nothing_restarts_nothing(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("ptouch")
        before = self.running(manifest)

        os.utime(manifest.full_path, (0, 0))
        await self.refresh()

        assert self.running(manifest) is before

    async def test_a_file_nothing_imports_restarts_nothing_even_once_it_is_imported(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pscratch")
        before = self.running(manifest)
        late = create_app_manifest("plate", self.app_dir)

        self.write_source(late)
        await self.refresh()
        self.write_source(late, PLAIN_APP + "\n    EDITED = True\n")
        await self.refresh()
        assert self.running(manifest) is before

        self.write_toml(manifest, late)
        await self.refresh()
        await self.refresh()

        assert self.running(late).EDITED
        assert self.running(manifest) is before

    async def test_a_broken_helper_fails_only_the_apps_that_import_it(self) -> None:
        sound_helper = new_helper_name()
        self.write_helper("VALUE = 1\n")
        write_app(self.app_dir, f"{sound_helper}.py", "VALUE = 1\n")
        broken, sound = await self.deploy("pbroken", "psound", helpers={"psound": sound_helper})

        self.write_helper("def broken(:\n")
        write_app(self.app_dir, f"{sound_helper}.py", "VALUE = 2\n")
        await self.refresh()

        assert self.status(broken) is ResourceStatus.FAILED
        assert self.running(sound).value() == 2

    async def test_a_failed_import_recovers_when_the_file_it_needs_appears(self) -> None:
        (manifest,) = await self.deploy("pmissing")
        assert self.status(manifest) is ResourceStatus.FAILED

        self.write_helper("VALUE = 3\n")
        await self.refresh()

        assert self.running(manifest).value() == 3

    async def test_a_fix_seen_while_reloading_another_app_still_recovers_the_failed_one(self) -> None:
        """A reload looks at the disk too, and must not make the next refresh think the fix is old news."""
        sound_helper = new_helper_name()
        write_app(self.app_dir, f"{sound_helper}.py", "VALUE = 1\n")
        failed, sound = await self.deploy("pfix", "pfixsound", helpers={"pfixsound": sound_helper})
        assert self.status(failed) is ResourceStatus.FAILED

        self.write_helper("VALUE = 4\n")
        await self.handler.reload_app(sound.app_key)
        await self.refresh()

        assert self.running(failed).value() == 4

    async def test_an_app_file_linked_from_outside_fails_without_restarting_the_others(self) -> None:
        """Such a file can't load, and its failure must not make every later refresh look like a code change."""
        self.write_helper("VALUE = 1\n")
        (healthy,) = await self.deploy("plinkok")
        linked = create_app_manifest("plinked", self.app_dir)
        outside = write_app(self.app_dir.parent / f"outside_{os.urandom(4).hex()}", linked.filename, "X = 1\n")
        (self.app_dir / linked.filename).symlink_to(outside)
        self.write_toml(healthy, linked)
        await self.refresh()
        assert self.status(linked) is ResourceStatus.FAILED
        self.write_helper("VALUE = 2\n")
        await self.refresh()
        before = self.running(healthy)

        await self.refresh()

        assert self.running(healthy) is before

    async def test_a_deleted_helper_is_not_served_from_memory(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pdeleted")

        (self.app_dir / f"{self.helper}.py").unlink()
        await self.refresh()

        assert self.status(manifest) is ResourceStatus.FAILED

    async def test_an_app_dir_edited_while_out_of_the_config_comes_back_on_new_code(self) -> None:
        self.write_helper("VALUE = 1\n")
        (kept,) = await self.deploy("pkept")
        other_dir = self.app_dir.parent / f"other_apps_{os.urandom(4).hex()}"
        other_helper = new_helper_name()
        write_app(other_dir, f"{other_helper}.py", "VALUE = 1\n")
        away = create_app_manifest("paway", other_dir)
        self.write_source(away, helper=other_helper)
        self.write_toml(kept, away)
        await self.refresh()
        assert self.running(away).value() == 1

        self.write_toml(kept)
        write_app(other_dir, f"{other_helper}.py", "VALUE = 2\n")
        await self.refresh()
        assert other_helper not in sys.modules
        self.write_toml(kept, away)
        await self.refresh()

        assert self.running(away).value() == 2

    async def test_every_stop_ends_before_the_swap_and_every_start_follows_it(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.write_helper("VALUE = 1\n")
        await self.deploy("porder", "porderb", source=f"import {self.helper}\n" + LOGGING_APP)
        probe.LOG.clear()
        swap = APP_CODE.swap

        def recording_swap(files: Collection[Path]) -> None:
            probe.LOG.append("swap")
            swap(files)

        monkeypatch.setattr(APP_CODE, "swap", recording_swap)
        self.write_helper("VALUE = 2\n")
        await self.refresh()

        assert [entry.split()[0] for entry in probe.LOG] == ["stop", "stop", "swap", "start", "start"]

    async def test_a_swap_that_breaks_partway_still_restarts_the_apps_and_the_next_refresh_retries_it(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.write_helper("VALUE = 1\n")
        manifests = await self.deploy("pswapfail", "pswapfailb")
        remove_cached_bytecode = module_setup.remove_cached_bytecode
        evicted: list[Path] = []

        def fail_after_one(path: Path) -> None:
            if evicted:
                raise RuntimeError("eviction broke")
            evicted.append(path)
            remove_cached_bytecode(path)

        self.write_helper("VALUE = 2\n")
        with monkeypatch.context() as patched:
            patched.setattr(loader, "remove_cached_bytecode", fail_after_one)
            await self.refresh()
        assert evicted, "Precondition: one module was evicted before the swap broke"
        assert [self.status(manifest) for manifest in manifests] == [ResourceStatus.RUNNING] * 2

        await self.refresh()

        assert [self.running(manifest).value() for manifest in manifests] == [2, 2]

    async def test_a_fix_another_app_saw_first_is_not_lost_when_the_swap_breaks(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """After the reload, only the record of what the last refresh acted on still shows the fix as a change."""
        sound_helper = new_helper_name()
        write_app(self.app_dir, f"{sound_helper}.py", "VALUE = 1\n")
        # The first app fails, because the helper it imports doesn't exist yet. The reload sees the fix first.
        failed, sound = await self.deploy("pkeepfix", "pkeepsound", helpers={"pkeepsound": sound_helper})
        self.write_helper("VALUE = 4\n")
        await self.handler.reload_app(sound.app_key)

        def fail(_path: Path) -> None:
            raise RuntimeError("eviction broke")

        write_app(self.app_dir, f"{sound_helper}.py", "VALUE = 2\n")
        with monkeypatch.context() as patched:
            patched.setattr(loader, "remove_cached_bytecode", fail)
            await self.refresh()
        assert self.status(failed) is ResourceStatus.FAILED, "Precondition: the broken swap didn't load the fix"

        await self.refresh()

        assert self.running(failed).value() == 4


class TestConfigChanges(AppPassTestBase):
    async def test_only_the_instance_whose_config_changed_restarts(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pone", app_config=[{"x": 1}, {"x": 2}])
        first, second = (f"{manifest.app_key}_{index}" for index in (0, 1))
        before = (self.running(manifest, first), self.running(manifest, second))

        self.write_toml(create_app_manifest("pone", self.app_dir, app_config=[{"x": 1}, {"x": 3}]))
        await self.refresh()

        assert self.running(manifest, first) is before[0]
        assert self.running(manifest, second) is not before[1]

    @pytest.mark.parametrize("lights", [["b", "a"], ["a", "b", "b"]], ids=["order", "repeat"])
    async def test_the_order_and_repeats_of_a_list_setting_are_changes(self, lights: list[str]) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("plist", app_config={"lights": ["a", "b"]})
        before = self.running(manifest)

        self.write_toml(create_app_manifest("plist", self.app_dir, app_config={"lights": lights}))
        await self.refresh()

        assert self.running(manifest) is not before

    async def test_reordering_instances_restarts_nothing_but_refetches_the_dashboard(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("preorder", app_config=[{"instance_name": "one"}, {"instance_name": "two"}])
        before = [self.running(manifest, name) for name in ("one", "two")]
        refetch = await self.next_load_completed()

        self.write_toml(
            create_app_manifest(
                "preorder", self.app_dir, app_config=[{"instance_name": "two"}, {"instance_name": "one"}]
            )
        )
        await self.refresh()

        await asyncio.wait_for(refetch.wait(), HANG_GUARD_TIMEOUT_SECONDS)
        assert [self.running(manifest, name) for name in ("one", "two")] == before

    @pytest.mark.parametrize("field", ["class_name", "store_key"])
    async def test_a_manifest_field_an_instance_is_built_from_restarts_it(self, field: str) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy(f"pfield{field[:5]}")
        source = PLAIN_APP.format(helper=self.helper, class_name=manifest.class_name)
        write_app(self.app_dir, manifest.filename, f"{source}\n\nclass Renamed({manifest.class_name}):\n    pass\n")
        await self.refresh()
        before = self.running(manifest)

        self.write_toml(edited(manifest, **{field: "Renamed"}))
        await self.refresh()

        assert self.running(manifest) is not before

    async def test_a_disabled_app_stops_and_its_debug_capture_ends(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pdisabled")
        self.handler.set_debug_capture(manifest.app_key, None, enabled=True)

        self.write_toml(edited(manifest, enabled=False))
        await self.refresh()

        assert self.status(manifest) is None
        assert self.handler.registry.debug_captured_names(manifest.app_key) == set()

    async def test_turning_autostart_off_leaves_the_app_running_but_starts_no_new_instance(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pauto", app_config=[{"x": 1}])
        first, second = (f"{manifest.app_key}_{index}" for index in (0, 1))
        before = self.running(manifest, first)

        grown = create_app_manifest("pauto", self.app_dir, app_config=[{"x": 1}, {"x": 2}])
        self.write_toml(edited(grown, autostart=False))
        await self.refresh()

        assert self.running(manifest, first) is before
        assert self.status(manifest, second) is None

    async def test_an_instance_added_to_a_hand_started_app_starts_with_it(self) -> None:
        """The hand start was for the whole app, so it covers an instance the config adds later."""
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pautorun", app_config=[{"x": 1}], autostart=False)
        await self.handler.start_app(manifest.app_key)

        grown = create_app_manifest("pautorun", self.app_dir, app_config=[{"x": 1}, {"x": 2}])
        self.write_toml(edited(grown, autostart=False))
        await self.refresh()

        assert self.status(manifest, f"{manifest.app_key}_1") is ResourceStatus.RUNNING

    async def test_an_edit_restarts_an_autostart_off_app_only_while_it_runs(self) -> None:
        self.write_helper("VALUE = 1\n")
        running, idle = await self.deploy("pmanual", "pidle", autostart=False)
        await self.handler.start_app(running.app_key)
        before = self.running(running)

        def with_setting(manifest: AppManifest) -> AppManifest:
            return edited(manifest, app_config={"instance_name": manifest.app_key, "speed": 2})

        self.write_toml(with_setting(running), with_setting(idle))
        await self.refresh()

        assert self.running(running) is not before
        assert self.status(idle) is None

    async def test_a_removed_app_stops_and_an_added_one_starts(self) -> None:
        self.write_helper("VALUE = 1\n")
        kept, removed = await self.deploy("pstay", "pgone")
        before = self.running(kept)

        added = create_app_manifest("pnew", self.app_dir)
        self.write_source(added)
        self.write_toml(kept, added)
        await self.refresh()

        assert self.running(kept) is before
        assert self.status(removed) is None
        assert removed.app_key not in self.handler.registry.manifests
        assert self.status(added) is ResourceStatus.RUNNING

    @pytest.mark.parametrize("gone", ["removed_app", "disabled_app", "removed_instance"])
    async def test_what_leaves_the_config_has_its_rows_retired_once_it_stopped(
        self, gone: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.write_helper("VALUE = 1\n")
        kept, leaving = await self.deploy("pretkeep", "pretgone", app_config=[{"x": 1}, {"x": 2}])
        second = f"{leaving.app_key}_1"  # an unnamed config block gets its position as a suffix
        assert self.running(leaving, second)
        still_running: list[bool] = []

        def retire() -> bool:
            still_running.append(self.handler.get(leaving.app_key, instance_name=second) is not None)
            return True

        monkeypatch.setattr(self.harness.hassette.database_service, "enqueue_retire_unconfigured_instances", retire)
        after = {
            "removed_app": [kept],
            "disabled_app": [kept, edited(leaving, enabled=False)],
            "removed_instance": [kept, create_app_manifest("pretgone", self.app_dir, app_config=[{"x": 1}])],
        }
        self.write_toml(*after[gone])
        await self.refresh()

        assert still_running == [False], "queued once, after the stop"

    async def test_a_reload_and_a_hand_stop_retire_no_rows(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pretstay")
        retired: list[str] = []

        def retire() -> bool:
            retired.append("queued")
            return True

        monkeypatch.setattr(self.harness.hassette.database_service, "enqueue_retire_unconfigured_instances", retire)
        await self.handler.reload_app(manifest.app_key)
        await self.handler.stop_app(manifest.app_key)

        assert retired == []

    async def test_a_code_change_tells_the_dashboard_to_refetch_and_a_reload_does_not(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("prefetch")
        hassette = self.harness.hassette
        send_event = hassette.send_event
        topics: list[str] = []

        async def recording_send(event: AnyEvent) -> None:
            topics.append(event.topic)
            await send_event(event)

        monkeypatch.setattr(hassette, "send_event", recording_send)
        await self.handler.reload_app(manifest.app_key)
        assert Topic.HASSETTE_EVENT_APP_LOAD_COMPLETED not in topics

        self.write_helper("VALUE = 2\n")
        await self.refresh()

        assert topics.count(Topic.HASSETTE_EVENT_APP_LOAD_COMPLETED) == 1

    async def test_adding_an_instance_starts_only_it(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pgrow", app_config=[{"instance_name": "first"}])
        first = self.running(manifest, "first")

        self.write_toml(edited(manifest, app_config=[{"instance_name": "second"}, {"instance_name": "first"}]))
        await self.refresh()

        assert self.running(manifest, "first") is first
        assert self.status(manifest, "second") is ResourceStatus.RUNNING

    async def test_an_instance_name_moving_to_another_app_stops_before_it_starts(self) -> None:
        """Listeners and jobs are owned by the name alone, so a late stop would remove the new instance's too."""
        old, new = await self.deploy("pfrom", "pto", source=LOGGING_APP)
        probe.LOG.clear()

        moved = old.app_key
        self.write_toml(
            edited(old, app_config={"instance_name": "stays_behind"}),
            edited(new, app_config=[{"instance_name": new.app_key}, {"instance_name": moved}]),
        )
        await self.refresh()

        assert probe.LOG[0] == f"stop {moved}"
        assert sorted(probe.LOG[1:]) == sorted([f"start {moved}", "start stays_behind"])

    async def test_an_invalid_config_changes_nothing_and_loses_nothing(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pinvalid")
        before = self.running(manifest)
        valid = self.toml_file.read_text()

        self.write_helper("VALUE = 2\n")
        self.toml_file.write_text("[hassette\nnot toml")
        await self.refresh()
        assert self.running(manifest) is before

        self.toml_file.write_text(valid)
        await self.refresh()
        assert self.running(manifest).value() == 2

    async def test_an_action_still_runs_while_the_config_is_invalid(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pinvalidact")
        self.toml_file.write_text("[hassette\nnot toml")

        refresh = asyncio.create_task(self.refresh())
        outcomes = await self.handler.stop_app(manifest.app_key)
        await refresh

        assert [outcome.result for outcome in outcomes] == [OutcomeResult.SUCCEEDED]
        assert self.status(manifest) is None

    async def test_every_instance_of_an_app_that_cannot_load_is_failed_and_left_alone(self) -> None:
        manifest, other = await self.deploy("pallfail", "pallother", app_config=[{"x": 1}, {"x": 2}])
        names = [f"{manifest.app_key}_{index}" for index in (0, 1)]
        errors = [self.handler.registry.get_instances(manifest.app_key)[name].error for name in names]
        assert errors[0] is not None
        assert errors[0] is errors[1]
        revision = self.handler.registry.status_revision

        self.write_toml(manifest, edited(other, display_name="Something else"))
        await self.refresh()

        assert [self.handler.registry.get_instances(manifest.app_key)[name].error for name in names] == errors
        assert self.handler.registry.status_revision > revision, "Precondition: the refresh installed the edit"


class TestIntent(AppPassTestBase):
    async def test_a_hand_stopped_app_stays_stopped_through_config_and_code_edits(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        self.write_helper("VALUE = 1\n")
        stopped, kept = await self.deploy("pstop", "pkeep")
        await self.handler.stop_app(stopped.app_key)

        self.write_source(stopped, PLAIN_APP + "\n    EDITED = True\n")
        self.write_toml(edited(stopped, app_config={"x": 5, "instance_name": stopped.app_key}), kept)
        with caplog.at_level(logging.INFO):
            await self.refresh()
            await self.refresh()

        assert self.status(stopped) is None
        held = [record for record in caplog.records if "stopped by hand" in record.getMessage()]
        assert len(held) == 1, "the skipped change is logged once, not on every refresh"

        await self.handler.start_app(stopped.app_key)
        assert self.running(stopped).EDITED
        assert self.running(stopped).app_config.model_extra["x"] == 5

    async def test_a_hand_stopped_instance_stays_stopped_while_its_sibling_restarts(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("psib", app_config=[{"x": 1}, {"x": 2}])
        first, second = (f"{manifest.app_key}_{index}" for index in (0, 1))
        await self.handler.stop_instance(manifest.app_key, first)

        self.write_helper("VALUE = 2\n")
        await self.refresh()

        assert self.status(manifest, first) is None
        assert self.running(manifest, second).value() == 2

    async def test_an_instance_added_to_a_hand_stopped_app_stays_off(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pgrow", app_config=[{"x": 1}])
        await self.handler.stop_app(manifest.app_key)

        self.write_toml(create_app_manifest("pgrow", self.app_dir, app_config=[{"x": 1}, {"x": 2}]))
        await self.refresh()

        assert self.handler.registry.tracked_names(manifest.app_key) == set()

    async def test_reloading_an_app_restarts_its_running_instances_and_leaves_a_stopped_one(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pmixed", app_config=[{"x": 1}, {"x": 2}])
        first, second = (f"{manifest.app_key}_{index}" for index in (0, 1))
        await self.handler.stop_instance(manifest.app_key, first)
        before = self.running(manifest, second)

        outcomes = await self.handler.reload_app(manifest.app_key)

        assert [(item.instance_name, item.left_stopped, item.reason) for item in outcomes] == [
            (first, True, LEFT_STOPPED_REASON),
            (second, False, None),
        ]
        assert self.status(manifest, first) is None
        assert self.running(manifest, second) is not before

    @pytest.mark.parametrize("per_instance", [False, True], ids=["stop_app", "stop_every_instance"])
    async def test_reloading_an_app_stopped_entirely_starts_nothing(self, per_instance: bool) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pallstop", app_config=[{"x": 1}, {"x": 2}])
        names = [f"{manifest.app_key}_{index}" for index in (0, 1)]
        if per_instance:
            for name in names:
                await self.handler.stop_instance(manifest.app_key, name)
        else:
            await self.handler.stop_app(manifest.app_key)

        outcomes = await self.handler.reload_app(manifest.app_key)
        await self.refresh()

        assert [item.reason for item in outcomes] == [LEFT_STOPPED_REASON] * 2
        assert self.handler.registry.tracked_names(manifest.app_key) == set()

    async def test_reloading_a_stopped_instance_by_name_leaves_it_stopped_until_started(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pnamed", app_config=[{"x": 1}, {"x": 2}])
        first = f"{manifest.app_key}_0"
        await self.handler.stop_instance(manifest.app_key, first)

        (outcome,) = await self.handler.reload_instance(manifest.app_key, first)
        assert outcome.reason == LEFT_STOPPED_REASON
        assert self.status(manifest, first) is None

        await self.handler.start_instance(manifest.app_key, first)
        assert self.status(manifest, first) is ResourceStatus.RUNNING

    async def test_a_reload_keeps_a_hand_stopped_app_off_for_an_instance_added_later(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pregrow", app_config=[{"x": 1}, {"x": 2}])
        first, second = (f"{manifest.app_key}_{index}" for index in (0, 1))
        await self.handler.stop_app(manifest.app_key)
        await self.handler.start_instance(manifest.app_key, second)

        await self.handler.reload_app(manifest.app_key)
        self.write_toml(create_app_manifest("pregrow", self.app_dir, app_config=[{"x": 1}, {"x": 2}, {"x": 3}]))
        await self.refresh()

        assert self.handler.registry.tracked_names(manifest.app_key) == {second}
        assert self.status(manifest, first) is None

    async def test_reloading_an_instance_whose_stop_failed_says_why_it_still_shows_failed(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pbadstop", source=LOGGING_APP + "        raise RuntimeError('stop broke')\n")
        await self.handler.stop_app(manifest.app_key)

        (outcome,) = await self.handler.reload_app(manifest.app_key)

        assert outcome.left_stopped
        assert outcome.reason is not None
        assert outcome.reason.startswith(f"{LEFT_STOPPED_REASON}; stop of app ")
        assert "RuntimeError" in outcome.reason
        assert self.status(manifest) is ResourceStatus.FAILED

    async def test_a_disabled_app_started_by_hand_survives_a_refresh(self) -> None:
        self.write_helper("VALUE = 1\n")
        disabled, other = await self.deploy("phand", "phandother")
        self.write_toml(edited(disabled, enabled=False), other)
        await self.refresh()
        assert self.status(disabled) is None

        await self.handler.start_app(disabled.app_key)
        self.write_helper("VALUE = 2\n")
        await self.refresh()

        assert self.running(disabled).value() == 2

    async def test_changing_enabled_replaces_what_was_asked_by_hand(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("ptoggle")
        await self.handler.stop_app(manifest.app_key)

        self.write_toml(edited(manifest, enabled=False))
        await self.refresh()
        self.write_toml(manifest)
        await self.refresh()

        assert self.status(manifest) is ResourceStatus.RUNNING

    async def test_leaving_the_config_drops_the_hand_stop(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pleave")
        await self.handler.stop_app(manifest.app_key)

        self.write_toml()
        await self.refresh()
        self.write_toml(manifest)
        await self.refresh()

        assert self.status(manifest) is ResourceStatus.RUNNING

    async def test_the_app_filter_beats_a_hand_start(self) -> None:
        self.write_helper("VALUE = 1\n")
        filtered, kept = await self.deploy("pfilter", "pfilterkeep")
        await self.handler.reload_app(filtered.app_key)

        self.write_toml(filtered, kept, only_apps=(kept.app_key,))
        await self.refresh()

        assert self.status(filtered) is None
        with pytest.raises(AppBlockedError):
            await self.handler.start_app(filtered.app_key)
        assert self.status(filtered) is None

    async def test_the_app_filter_also_covers_a_disabled_app(self) -> None:
        self.write_helper("VALUE = 1\n")
        disabled, kept = await self.deploy("pfilterdis", "pfilterkept")
        self.write_toml(edited(disabled, enabled=False), kept, only_apps=(kept.app_key,))
        await self.refresh()

        with pytest.raises(AppBlockedError):
            await self.handler.start_app(disabled.app_key)

        assert self.status(disabled) is None

    async def test_a_failed_hand_stop_stays_failed_until_acted_on(self) -> None:
        source = LOGGING_APP + "        raise RuntimeError('stop broke')\n"
        manifest, other = await self.deploy("pfailstop", "pfailother", source=source)
        await self.handler.stop_app(manifest.app_key)
        assert self.status(manifest) is ResourceStatus.FAILED

        self.write_toml(manifest, edited(other, app_config={"x": 1, "instance_name": other.app_key}))
        await self.refresh()
        assert self.status(manifest) is ResourceStatus.FAILED

        await self.handler.stop_app(manifest.app_key)
        assert self.status(manifest) is None


class TestSingleAppReload(AppPassTestBase):
    async def test_it_reuses_the_loaded_code_and_says_newer_code_is_on_disk(self) -> None:
        self.write_helper("VALUE = 1\n")
        reloaded, other = await self.deploy("preload", "preother")
        before = (self.running(reloaded), self.running(other))
        (clean,) = await self.handler.reload_app(reloaded.app_key)
        assert clean.reason is None

        self.write_helper("VALUE = 2\n")
        (outcome,) = await self.handler.reload_app(reloaded.app_key)
        (started,) = await self.handler.start_app(other.app_key)

        assert self.running(reloaded) is not before[0]
        assert self.running(reloaded).value() == 1
        assert self.running(other) is before[1]
        assert outcome.reason == NEWER_CODE_NOTE
        assert started.reason == f"{ALREADY_RUNNING_REASON}; {NEWER_CODE_NOTE}"

    @pytest.mark.parametrize("action", ["start_app", "reload_app"])
    async def test_it_retries_an_import_that_failed(self, action: str) -> None:
        self.write_helper("VALUE = oops\n")
        (manifest,) = await self.deploy(f"pretry{action[:3]}")
        assert self.status(manifest) is ResourceStatus.FAILED

        self.write_helper("VALUE = 5555\n")  # as long as the broken source, so only the content tells them apart
        (outcome,) = await getattr(self.handler, action)(manifest.app_key)

        assert outcome.result is OutcomeResult.SUCCEEDED
        assert self.running(manifest).value() == 5555

    async def test_a_failed_start_says_newer_code_is_on_disk(self) -> None:
        """A start that imports an unloaded file against older helpers can fail, and the note is what explains it."""
        self.write_helper("VALUE = 1\n")
        loaded, failed = await self.deploy("pmixok", "pmixfail", helpers={"pmixfail": "no_such_helper"})
        self.write_helper("VALUE = 2\nADDED = 3\n")
        self.write_source(failed, f"from {self.helper} import ADDED\n" + PLAIN_APP)

        (outcome,) = await self.handler.start_app(failed.app_key)

        assert self.running(loaded).value() == 1
        assert outcome.result is OutcomeResult.FAILED
        assert outcome.reason is not None
        assert outcome.reason.endswith(NEWER_CODE_NOTE)

    async def test_a_loaded_app_that_failed_to_start_needs_a_refresh(self) -> None:
        source = PLAIN_APP + "\n    async def on_initialize(self) -> None:\n        raise RuntimeError('nope')\n"
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pinitfail", source=source)

        self.write_source(manifest)
        (outcome,) = await self.handler.reload_app(manifest.app_key)
        assert outcome.result is OutcomeResult.FAILED

        await self.refresh()
        assert self.status(manifest) is ResourceStatus.RUNNING

    async def test_an_app_that_left_the_config_reports_it(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pgone")

        self.write_toml()
        refresh = asyncio.create_task(self.refresh())
        with pytest.raises(AppRemovedError):
            await self.handler.reload_app(manifest.app_key)
        await refresh

        assert self.status(manifest) is None
