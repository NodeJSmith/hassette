"""Tests for Resource.start_children_and_wait().

Verifies:
- Happy path: all children start and become ready
- Empty children: returns immediately without error
- Timeout: raises TimeoutError with diagnostic listing
- Shutdown during wait: raises TimeoutError
- Failed child initialization: raises a new ResourceFailedError for the first failed child at once
  (spec 172 D6), and a RuntimeError when every failed child was cancelled
"""

import asyncio

import pytest

from hassette.exceptions import ResourceFailedError
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready
from hassette.resources.operations import children_failed_error, start_children_and_wait
from hassette.utils.service_utils import WaveOutcome, WaveResult
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS
from tests.support.mock_hassette import make_mock_hassette


class Parent(Resource):
    """Minimal parent resource for testing."""

    async def on_initialize(self) -> None:
        pass


class ReadyOnInit(Resource):
    """Child that becomes ready immediately on initialize."""

    async def on_initialize(self) -> None:
        mark_ready(self, "initialized")


class FailsOnInit(Resource):
    """Child whose initialization raises after it already marked itself ready."""

    async def on_initialize(self) -> None:
        mark_ready(self, "initialized")
        raise ValueError("bad config")


class OtherFailsOnInit(Resource):
    """A second failing child, with a different error."""

    async def on_initialize(self) -> None:
        raise OSError("disk gone")


class NeverReady(Resource):
    """Child that never signals readiness."""

    async def on_initialize(self) -> None:
        pass


@pytest.fixture
def parent() -> Parent:
    return Parent(make_mock_hassette(sealed=False))


async def test_all_children_become_ready(parent: Parent):
    parent.add_child(ReadyOnInit)
    parent.add_child(ReadyOnInit)

    await start_children_and_wait(parent, timeout=HANG_GUARD_TIMEOUT_SECONDS)

    assert all(c.is_ready() for c in parent.children)


async def test_empty_children_is_noop(parent: Parent):
    await start_children_and_wait(parent, timeout=HANG_GUARD_TIMEOUT_SECONDS)

    assert parent.children == []


async def test_timeout_raises_with_diagnostics(parent: Parent):
    parent.add_child(ReadyOnInit)
    parent.add_child(NeverReady)

    with pytest.raises(TimeoutError, match=r"timed out after 0\.1s.*NeverReady"):
        await start_children_and_wait(parent, timeout=0.1)


async def test_shutdown_during_wait_raises(parent: Parent):
    parent.add_child(NeverReady)

    parent.hassette.shutdown_event.set()

    with pytest.raises(TimeoutError, match="shutdown during wait"):
        await start_children_and_wait(parent, timeout=1.0)


async def test_failed_child_raises_without_waiting_for_timeout(parent: Parent):
    parent.add_child(ReadyOnInit)
    failing = parent.add_child(FailsOnInit)

    with pytest.raises(ResourceFailedError, match="bad config") as exc_info:
        await asyncio.wait_for(start_children_and_wait(parent, timeout=60.0), timeout=5.0)

    error = exc_info.value
    assert error.resource_name == failing.unique_name, "names the failed child, not the parent"
    assert isinstance(error.original, ValueError)
    assert isinstance(error.__cause__, ResourceFailedError)
    assert error.__cause__ is not error, "a new instance: the child's own, shared with its awaiters, isn't reused"


async def test_failed_child_error_names_the_other_failed_children(parent: Parent):
    first = parent.add_child(FailsOnInit)
    parent.add_child(OtherFailsOnInit)

    with pytest.raises(ResourceFailedError) as exc_info:
        await start_children_and_wait(parent, timeout=5.0)

    assert exc_info.value.resource_name == first.unique_name
    assert "other failed children: OtherFailsOnInit (OSError: disk gone)" in str(exc_info.value)


def test_all_cancelled_children_fall_back_to_runtime_error(parent: Parent):
    child = parent.add_child(NeverReady)
    result = WaveResult(WaveOutcome.FAILED, resources=(child,), errors=(None,))

    error = children_failed_error(parent, result)

    assert type(error) is RuntimeError
    assert "NeverReady (cancelled)" in str(error)


def test_mixed_wave_picks_the_first_wrapper_and_names_the_rest(parent: Parent):
    """A cancelled entry is skipped, the first wrapper is chosen, and every other child is named (D6)."""
    cancelled = parent.add_child(NeverReady)
    wrapped = parent.add_child(FailsOnInit)
    plain = parent.add_child(OtherFailsOnInit)
    child_error = ResourceFailedError(wrapped.unique_name, "initialize", ValueError("bad config"))
    result = WaveResult(
        WaveOutcome.FAILED, resources=(cancelled, wrapped, plain), errors=(None, child_error, OSError("disk gone"))
    )

    error = children_failed_error(parent, result)

    assert isinstance(error, ResourceFailedError)
    assert error.resource_name == wrapped.unique_name
    assert error.__cause__ is child_error
    assert "other failed children: NeverReady (cancelled), OtherFailsOnInit (OSError: disk gone)" in str(error)
