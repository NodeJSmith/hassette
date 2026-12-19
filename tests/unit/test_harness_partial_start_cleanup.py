"""A harness's root is current only between start and stop, and a failed start restores the previous root (#4259).

``HassetteHarness.start()`` makes its freshly built root current before it starts the tree and waits for the initial
state capability. When that fails, both ``AppTestHarness`` and a bare ``async with HassetteHarness(...)`` must still
restore the previous root, or the leak breaks later tests on the same worker (spec 179 D1, D5).
"""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from hassette import context
from hassette.app import App
from hassette.core.session_manager import SessionManager
from hassette.core.state_proxy import StateProxy
from hassette.exceptions import FatalError
from hassette.testing import AppTestHarness, HassetteHarness, make_test_config
from hassette.testing._harness_resources import HarnessHassette
from hassette.testing.build_harness import build_harness


class _PartialStartApp(App):
    """App whose harness never gets far enough to instantiate it."""


@contextmanager
def _initial_state_never_arrives() -> Iterator[None]:
    """Start the whole tree, then fail the wait for StateProxy's initial state capability: a partial start."""
    with (
        patch.object(StateProxy, "wait_initial_state_capability", AsyncMock(return_value=False)),
        pytest.raises(TimeoutError, match="initial state capability"),
    ):
        yield


@contextmanager
def _session_tracking_fails() -> Iterator[None]:
    """Fail startup right after the database wave, before the bus's wave starts."""
    with (
        patch.object(SessionManager, "create_session", AsyncMock(side_effect=RuntimeError("no session row"))),
        pytest.raises(FatalError, match="session tracking"),
    ):
        yield


async def test_app_harness_restores_the_previous_root_when_start_fails(tmp_path: Path) -> None:
    before = context.try_get_hassette()

    with _initial_state_never_arrives():
        async with AppTestHarness(_PartialStartApp, config={}, tmp_path=tmp_path):
            pytest.fail("harness should not have started")

    assert context.try_get_hassette() is before


async def test_bare_harness_restores_the_previous_root_when_start_fails(tmp_path: Path) -> None:
    before = context.try_get_hassette()
    harness = HassetteHarness(make_test_config(data_dir=tmp_path))

    with _initial_state_never_arrives():
        async with harness:
            pytest.fail("harness should not have started")

    assert context.try_get_hassette() is before


async def test_the_root_is_current_only_between_start_and_stop(tmp_path: Path) -> None:
    before = context.try_get_hassette()

    async with HassetteHarness(make_test_config(data_dir=tmp_path)) as harness:
        assert context.get_hassette() is harness.hassette

    assert context.try_get_hassette() is before


async def test_a_nested_harness_hands_the_outer_root_back_when_it_stops(tmp_path: Path) -> None:
    async with HassetteHarness(make_test_config(data_dir=tmp_path / "outer")) as outer:
        async with HassetteHarness(make_test_config(data_dir=tmp_path / "inner")) as inner:
            assert context.get_hassette() is inner.hassette
        assert context.get_hassette() is outer.hassette


async def test_harness_closes_event_channel_when_bus_never_started(tmp_path: Path) -> None:
    """A start that fails before the bus enters its drain loop leaves no event channel open.

    The bus has taken no receive clone yet, so the failed startup closing the channel's own pair is all that's
    needed.
    """
    harness = HassetteHarness(make_test_config(data_dir=tmp_path))

    with _session_tracking_fails():
        async with harness:
            pytest.fail("harness should not have started")

    assert harness.hassette.event_streams_closed
    # Events counted before a drain loop that never ran are forgotten, so teardown didn't wait on them.
    assert harness.hassette.bus_service.is_dispatch_idle


async def test_loop_hooks_stay_installed_and_are_not_wrapped_again(tmp_path: Path) -> None:
    """The loop hooks name no root, so a stopped harness leaves them in place and the next one reuses them (D4)."""
    loop = asyncio.get_running_loop()

    async with HassetteHarness(make_test_config(data_dir=tmp_path / "first")):
        factory, handler = loop.get_task_factory(), loop.get_exception_handler()

    assert loop.get_task_factory() is factory
    assert loop.get_exception_handler() is handler

    async with HassetteHarness(make_test_config(data_dir=tmp_path / "second")):
        assert loop.get_task_factory() is factory
        assert loop.get_exception_handler() is handler


async def test_startup_failure_survives_a_teardown_failure(tmp_path: Path) -> None:
    """A teardown failure after a failed start is a note on the startup failure, not a replacement for it (#4692)."""
    before = context.try_get_hassette()
    harness = HassetteHarness(make_test_config(data_dir=tmp_path))
    real_shutdown = HarnessHassette.shutdown

    async def shutdown_then_fail(self: HarnessHassette) -> None:
        await real_shutdown(self)
        raise RuntimeError("root shutdown blew up")

    with (
        patch.object(HarnessHassette, "shutdown", shutdown_then_fail),
        patch.object(StateProxy, "wait_initial_state_capability", AsyncMock(return_value=False)),
        pytest.raises(TimeoutError, match="initial state capability") as exc_info,
    ):
        async with harness:
            pytest.fail("harness should not have started")

    notes = getattr(exc_info.value, "__notes__", [])
    assert any("teardown also failed" in note and "root shutdown blew up" in note for note in notes)
    assert context.try_get_hassette() is before


async def test_build_harness_reloads_config_when_stop_fails(tmp_path: Path) -> None:
    """``build_harness`` still reloads the config when ``stop()`` raises its teardown group (#4692)."""
    harness = HassetteHarness(make_test_config(data_dir=tmp_path))
    real_stop = harness.stop

    async def stop_then_fail() -> None:
        await real_stop()
        raise ExceptionGroup("errors during harness teardown", [RuntimeError("teardown blew up")])

    with (
        patch.object(harness, "stop", stop_then_fail),
        patch.object(type(harness.config), "reload", autospec=True) as reload,
        pytest.raises(ExceptionGroup, match="errors during harness teardown"),
    ):
        async with build_harness(harness):
            pass

    reload.assert_called_once_with(harness.config)
