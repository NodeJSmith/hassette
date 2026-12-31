"""Reloading one app, or one of its instances, through the app pass: what restarts, and what is left stopped."""

import asyncio

import pytest
from hassette_wire import ResourceStatus

from hassette.core.app_lifecycle.common import (
    ALREADY_RUNNING_REASON,
    DISABLED_REASON,
    LEFT_STOPPED_REASON,
    NEWER_CODE_NOTE,
    NOT_RUNNING_REASON,
)
from hassette.exceptions import AppRemovedError
from hassette.schemas.app_outcomes import OutcomeResult
from tests.support.app_pass import LOGGING_APP, PLAIN_APP, AppPassTestBase, edited
from tests.support.helpers import create_app_manifest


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

    @pytest.mark.parametrize("per_instance", [False, True], ids=["reload_app", "reload_instance"])
    @pytest.mark.parametrize("started_by_hand", [False, True], ids=["from_config", "started_by_hand"])
    async def test_a_reload_served_with_the_edit_that_disables_the_app_stops_it(
        self, started_by_hand: bool, per_instance: bool
    ) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pdisable", autostart=not started_by_hand)
        if started_by_hand:
            await self.handler.start_app(manifest.app_key)
        assert self.status(manifest) is ResourceStatus.RUNNING

        self.write_toml(edited(manifest, enabled=False))
        refresh = asyncio.create_task(self.refresh())
        if per_instance:
            (outcome,) = await self.handler.reload_instance(manifest.app_key, manifest.app_key)
        else:
            (outcome,) = await self.handler.reload_app(manifest.app_key)
        await refresh

        assert self.status(manifest) is None
        assert outcome.result is OutcomeResult.SUCCEEDED
        assert (outcome.left_stopped, outcome.reason) == (True, DISABLED_REASON)
        await self.refresh()
        assert self.status(manifest) is None

    async def test_an_instance_the_disabling_edit_also_removed_is_not_said_to_be_startable(self) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pdisablecut", app_config=[{"x": 1}, {"x": 2}])

        self.write_toml(create_app_manifest("pdisablecut", self.app_dir, app_config=[{"x": 1}], enabled=False))
        refresh = asyncio.create_task(self.refresh())
        outcomes = await self.handler.reload_app(manifest.app_key)
        await refresh

        assert self.handler.registry.tracked_names(manifest.app_key) == set()
        assert [(item.left_stopped, item.reason) for item in outcomes] == [(True, DISABLED_REASON), (False, None)]

    async def test_a_stop_that_fails_as_the_edit_disables_the_app_is_still_reported(self) -> None:
        source = LOGGING_APP + "        raise RuntimeError('stop broke')\n"
        (manifest,) = await self.deploy("pdisablefail", source=source)

        self.write_toml(edited(manifest, enabled=False))
        refresh = asyncio.create_task(self.refresh())
        (outcome,) = await self.handler.reload_app(manifest.app_key)
        await refresh

        assert outcome.result is OutcomeResult.FAILED
        assert not outcome.left_stopped
        assert outcome.reason is not None
        assert "RuntimeError" in outcome.reason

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

    @pytest.mark.parametrize(
        ("enabled", "autostart"), [(True, False), (False, True)], ids=["autostart_off", "disabled"]
    )
    async def test_reloading_an_app_starts_no_instance_that_was_not_running(
        self, enabled: bool, autostart: bool
    ) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy(
            "pidlepart", app_config=[{"x": 1}, {"x": 2}], enabled=enabled, autostart=autostart
        )
        first, second = (f"{manifest.app_key}_{index}" for index in (0, 1))
        await self.handler.start_instance(manifest.app_key, first)
        before = self.running(manifest, first)

        outcomes = await self.handler.reload_app(manifest.app_key)
        await self.refresh()

        assert [(item.instance_name, item.left_stopped, item.reason) for item in outcomes] == [
            (first, False, None),
            (second, True, NOT_RUNNING_REASON),
        ]
        assert self.running(manifest, first) is not before
        assert self.status(manifest, second) is None

    @pytest.mark.parametrize("per_instance", [False, True], ids=["reload_app", "reload_instance"])
    async def test_reloading_an_app_that_never_ran_starts_nothing(self, per_instance: bool) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pidlewhole", autostart=False)

        if per_instance:
            outcomes = await self.handler.reload_instance(manifest.app_key, manifest.app_key)
        else:
            outcomes = await self.handler.reload_app(manifest.app_key)
        await self.refresh()

        assert [(item.left_stopped, item.reason) for item in outcomes] == [(True, NOT_RUNNING_REASON)]
        assert self.status(manifest) is None

    async def test_reloading_an_autostart_off_app_retries_a_failed_instance(self) -> None:
        self.write_helper("VALUE = oops\n")
        (manifest,) = await self.deploy("pidlefail", autostart=False)
        await self.handler.start_app(manifest.app_key)
        assert self.status(manifest) is ResourceStatus.FAILED

        self.write_helper("VALUE = 1\n")
        await self.handler.reload_app(manifest.app_key)

        assert self.status(manifest) is ResourceStatus.RUNNING
