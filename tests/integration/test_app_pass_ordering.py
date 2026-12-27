"""One pass at a time: what waits, what shares a run, and who may not ask."""

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any
from unittest.mock import patch

import pytest
from hassette_wire import ResourceStatus

from hassette.config.classes import AppManifest
from hassette.core.app_lifecycle.common import STOP_FAILED_PREFIX
from hassette.exceptions import AppActionFromHookError, AppActionsClosedError
from hassette.schemas.app_outcomes import OutcomeResult
from hassette.testing import make_state_dict, wait_for
from tests.support import app_pass_probe as probe
from tests.support.app_pass import AppPassTestBase
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS, create_app_manifest

GATED_APP = """
from hassette import App
from tests.support.app_pass_probe import GATES, LOG


class {class_name}(App):
    async def on_initialize(self) -> None:
        LOG.append(f"start {{self.instance_name}}")
        GATES[f"{{self.instance_name}} starting"].set()
        await GATES[f"{{self.instance_name}} may start"].wait()

    async def on_shutdown(self) -> None:
        LOG.append(f"stop {{self.instance_name}}")
"""

HOOK_APP = """
from hassette import App
from tests.support.app_pass_probe import ERRORS, GATES, LOG


class {class_name}(App):
    async def on_initialize(self) -> None:
        self.bus.on_state_change("light.stop_me", handler=self.stop_self, name="stop_me")
        for call in (self.ask(), self.task_bucket.spawn(self.ask(), name="ask")):
            await call
        self.task_bucket.spawn(self.ask_later(), name="ask_later")

    async def on_shutdown(self) -> None:
        await self.ask()

    async def ask(self) -> None:
        try:
            await self.hassette.app_handler.stop_app("someone_else")
        except Exception as exc:
            ERRORS.append(exc)

    async def ask_later(self) -> None:
        await GATES["hook returned"].wait()
        await self.hassette.app_handler.stop_app("someone_else")
        GATES["asked later"].set()

    async def stop_self(self) -> None:
        LOG.append("stopping myself")
        await self.hassette.app_handler.stop_app(self.app_key)
"""

SYNC_HOOK_APP = """
from hassette import AppSync
from tests.support.app_pass_probe import ERRORS


class {class_name}(AppSync):
    def on_initialize_sync(self) -> None:
        try:
            self.task_bucket.run_sync(self.hassette.app_handler.stop_app("someone_else"))
        except Exception as exc:
            ERRORS.append(exc)
"""

RUN_DURING_HOOK_APP = """
from hassette import App
from tests.support.app_pass_probe import ERRORS, GATES


class {class_name}(App):
    async def on_initialize(self) -> None:
        START_THE_RUN
        await GATES["asking"].wait()

    async def ask(self) -> None:
        # Nothing else runs between the set and the call's own check, so the hook is still waiting then.
        GATES["asking"].set()
        try:
            await self.hassette.app_handler.stop_app("someone_else")
        except Exception as exc:
            ERRORS.append(exc)
        GATES["answered"].set()
"""


class TestOnePassAtATime(AppPassTestBase):
    async def deploy_gated(
        self, *suffixes: str, source: str = GATED_APP
    ) -> tuple[list[AppManifest], asyncio.Task[None]]:
        """Deploy apps that hang in ``on_initialize``, and return once every one of them is there."""
        manifests = [create_app_manifest(name, self.app_dir) for name in suffixes]
        for manifest in manifests:
            self.write_source(manifest, source)
        self.write_toml(*manifests)
        deploying = asyncio.create_task(self.refresh())
        for manifest in manifests:
            await asyncio.wait_for(
                probe.GATES[f"{manifest.app_key} starting"].wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS
            )
        return manifests, deploying

    def let_start(self, manifest: AppManifest) -> None:
        probe.GATES[f"{manifest.app_key} may start"].set()

    async def queue_up(self, action: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        """Start an action a running pass holds up, and return its task once the request is in the queue."""
        queue = self.handler.lifecycle.queue
        add_action = queue.add_action
        queued = asyncio.Event()

        def add_and_signal(*args: Any) -> Any:
            result = add_action(*args)
            queued.set()
            return result

        with patch.object(queue, "add_action", add_and_signal):
            task = asyncio.create_task(action)
            await asyncio.wait_for(queued.wait(), HANG_GUARD_TIMEOUT_SECONDS)
        return task

    async def test_apps_start_concurrently_and_a_stop_waits_for_the_pass(self) -> None:
        (first, second), deploying = await self.deploy_gated("pga", "pgb")

        stopping = await self.queue_up(self.handler.stop_app(first.app_key))
        self.let_start(first)
        await wait_for(lambda: self.status(first) is ResourceStatus.RUNNING, desc="the first app to start")
        assert not stopping.done()
        assert f"stop {first.app_key}" not in probe.LOG

        self.let_start(second)
        (outcome,) = await stopping
        await deploying

        assert outcome.result is OutcomeResult.SUCCEEDED
        assert self.status(first) is None
        assert self.status(second) is ResourceStatus.RUNNING

    async def test_an_action_that_waits_says_what_it_waits_for(self, caplog: pytest.LogCaptureFixture) -> None:
        (slow,), deploying = await self.deploy_gated("pslow")

        with caplog.at_level(logging.INFO):
            waiting = await self.queue_up(self.handler.stop_app(slow.app_key))
            self.let_start(slow)
            await waiting
            await deploying

        waits = [record.getMessage() for record in caplog.records if "is waiting for" in record.getMessage()]
        assert waits == [
            f"The stop of app '{slow.app_key}' is waiting for the app changes in progress "
            f"(starting or stopping: '{slow.app_key}')"
        ]

        caplog.clear()
        with caplog.at_level(logging.INFO):
            await self.handler.stop_app(slow.app_key)
        assert "is waiting for" not in caplog.text, "nothing else was running"

    async def test_repeated_requests_share_one_run_and_different_ones_run_in_order(self) -> None:
        (manifest,), deploying = await self.deploy_gated("pqueue")
        probe.LOG.clear()

        reloads = [await self.queue_up(self.handler.reload_app(manifest.app_key)) for _ in range(3)]
        stop = await self.queue_up(self.handler.stop_app(manifest.app_key))
        self.let_start(manifest)
        results = await asyncio.gather(*reloads)
        await stop
        await deploying

        key = manifest.app_key
        assert [f"stop {key}", f"start {key}", f"stop {key}"] == probe.LOG
        assert results[0] is results[1] is results[2]
        assert self.status(manifest) is None

    async def test_an_action_runs_even_if_its_caller_stops_waiting(self) -> None:
        (manifest,), deploying = await self.deploy_gated("pcancel")

        stop = await self.queue_up(self.handler.stop_app(manifest.app_key))
        stop.cancel()
        self.let_start(manifest)
        await deploying
        await self.refresh()

        assert self.status(manifest) is None

    async def test_an_unexpected_error_fails_its_requests_and_the_next_pass_still_runs(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.write_helper("VALUE = 1\n")
        (manifest,) = await self.deploy("pcrash")
        lifecycle = self.handler.lifecycle

        async def crash(*_args: object) -> None:
            raise RuntimeError("the pass broke")

        with monkeypatch.context() as patched:
            patched.setattr(lifecycle, "_start_planned", crash)
            with pytest.raises(RuntimeError, match="the pass broke"):
                await self.handler.reload_app(manifest.app_key)
        assert self.status(manifest) is None, "Precondition: it broke between the stop and the start"

        await self.refresh()

        assert self.status(manifest) is ResourceStatus.RUNNING

    async def test_an_app_cancelled_by_its_own_code_fails_alone(self) -> None:
        """A cancellation the pass didn't ask for is that app's failure, and must not end the task that runs passes."""
        source = """
import asyncio
from hassette import App


class {class_name}(App):
    async def on_initialize(self) -> None:
        cancelled = asyncio.get_running_loop().create_future()
        cancelled.cancel()
        await cancelled
"""
        (cancelled,) = await self.deploy("pselfcancel", source=source)
        assert self.status(cancelled) is ResourceStatus.FAILED

        (outcome,) = await self.handler.reload_app(cancelled.app_key)

        assert outcome.result is OutcomeResult.FAILED
        assert outcome.reason is not None
        assert "cancelled" in outcome.reason

    async def test_an_app_whose_shutdown_hook_fails_still_restarts_and_the_outcome_says_so(self) -> None:
        source = GATED_APP + '        raise RuntimeError("stop blew up")\n'
        (manifest,), deploying = await self.deploy_gated("pbadstop", source=source)
        self.let_start(manifest)
        await deploying
        stopped = self.running(manifest)

        (outcome,) = await self.handler.reload_app(manifest.app_key)

        key = manifest.app_key
        assert [f"start {key}", f"stop {key}", f"start {key}"] == probe.LOG
        assert stopped.status is not ResourceStatus.RUNNING
        assert outcome.result is OutcomeResult.SUCCEEDED
        assert outcome.reason is not None
        assert outcome.reason.startswith(STOP_FAILED_PREFIX)
        assert "a shutdown hook raised RuntimeError" in outcome.reason

    async def test_shutdown_fails_the_running_and_the_waiting_action(self) -> None:
        (manifest, other), deploying = await self.deploy_gated("pexit", "pexitb")
        waiting = await self.queue_up(self.handler.stop_app(other.app_key))

        assert self.handler._serve_task is not None
        self.handler._serve_task.cancel()

        with pytest.raises(AppActionsClosedError):
            await waiting
        await deploying
        with pytest.raises(AppActionsClosedError):
            await self.handler.start_app(manifest.app_key)


class TestActionsFromAppCode(AppPassTestBase):
    async def test_a_hook_that_asks_for_an_action_gets_an_error_at_once(self) -> None:
        (manifest,) = await self.deploy("phook", source=HOOK_APP)
        assert [type(exc) for exc in probe.ERRORS] == [AppActionFromHookError] * 2, "the hook's own call and its task's"
        assert self.status(manifest) is ResourceStatus.RUNNING

        await self.handler.stop_app(manifest.app_key)
        assert [type(exc) for exc in probe.ERRORS] == [AppActionFromHookError] * 3

    async def test_a_shutdown_hook_gets_the_same_error_at_process_exit(self) -> None:
        """The queue has closed by then, but the hook's own mistake is still what the error names."""
        await self.deploy("pexithook", source=HOOK_APP)
        probe.ERRORS.clear()

        assert self.handler._serve_task is not None
        self.handler._serve_task.cancel()
        await asyncio.wait({self.handler._serve_task}, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        await self.handler.lifecycle.shutdown_all()

        assert [type(exc) for exc in probe.ERRORS] == [AppActionFromHookError]

    async def test_a_task_a_hook_left_running_may_ask_once_the_hook_returned(self) -> None:
        await self.deploy("plater", source=HOOK_APP)

        probe.GATES["hook returned"].set()

        await asyncio.wait_for(probe.GATES["asked later"].wait(), HANG_GUARD_TIMEOUT_SECONDS)

    async def test_a_sync_hook_gets_the_error_too(self) -> None:
        await self.deploy("psync", source=SYNC_HOOK_APP)

        assert [type(exc) for exc in probe.ERRORS] == [AppActionFromHookError]

    @pytest.mark.parametrize(
        "start_the_run",
        [
            pytest.param(
                'self.bus.on_state_change("light.on_now", handler=self.ask, name="ask", immediate=True)',
                id="immediate_handler",
            ),
            pytest.param('self.scheduler.run_in(self.ask, 3600, name="ask").submit()', id="submitted_job"),
        ],
    )
    async def test_a_handler_or_job_may_ask_while_the_hook_that_started_it_still_runs(self, start_the_run: str) -> None:
        await self.harness.seed_state("light.on_now", make_state_dict("light.on_now", "on"))

        await self.deploy("pduring", source=RUN_DURING_HOOK_APP.replace("START_THE_RUN", start_the_run))

        await asyncio.wait_for(probe.GATES["answered"].wait(), HANG_GUARD_TIMEOUT_SECONDS)
        assert probe.ERRORS == []

    async def test_a_handler_can_stop_its_own_app(self) -> None:
        (manifest,) = await self.deploy("pself", source=HOOK_APP)

        handler = self.running(manifest).task_bucket.spawn(self.running(manifest).stop_self(), name="stop_self")
        await asyncio.wait({handler}, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        await self.refresh()

        assert probe.LOG == ["stopping myself"]
        assert self.status(manifest) is None
