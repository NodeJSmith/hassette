"""Shared fixtures for bus integration tests."""

import asyncio
import typing
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from hassette.bus import duration_timer
from hassette.resources.lifecycle import mark_ready
from hassette.testing import HassetteHarness

if TYPE_CHECKING:
    from hassette import Hassette
    from hassette.bus import Bus

DURATION = 0.2  # 200 ms — wide enough for CI scheduling jitter
ASYNC_SAFETY_TIMEOUT = 2.0  # safety ceiling awaiting an async completion signal (timer, immediate-fire, error handler)
PARTIAL_HOLD = DURATION * 0.3  # hold time elapsed before a mid-cycle action (cancel, attribute refresh)
NEAR_HALF_HOLD = DURATION * 0.4  # roughly half the duration — puts a timer partway through its cycle
REGISTRATION_SETTLE_DELAY = 0.05  # let listener registration complete before inspecting router state
CANCEL_SETTLE_DELAY = 0.02  # let cancellation-listener add/remove settle before inspecting router state

# Shared by the immediate+duration "elapsed boundary" test pairs in test_bus_immediate.py and
# test_bus_error_handler_combos.py — each pair seeds a last_changed offset on one side of the
# elapsed>=duration boundary and shares the same duration value.
ELAPSED_BOUNDARY_DURATION = 5.0  # duration used across every elapsed-boundary test pair
ELAPSED_EXCEEDS_OFFSET_SECONDS = 10  # last_changed offset landing on the "elapsed >= duration" side
ELAPSED_REMAINING_OFFSET_SECONDS = 3  # last_changed offset landing on the "elapsed < duration" side
REMAINING_FIRE_TIMEOUT = 4.0  # wait for the timer to fire after the remaining ~2s, plus margin


@pytest.fixture
async def bus_harness(test_config) -> AsyncIterator[tuple[HassetteHarness, "Hassette", "Bus"]]:
    """Fresh harness with bus + state_proxy for bus integration tests.

    Marks the state proxy ready. State is seeded via harness.seed_state().
    The api mock returns an empty state list so load_cache succeeds without HTTP.
    """
    harness = HassetteHarness(test_config, skip_global_set=False)
    harness.with_bus().with_scheduler().with_state_proxy().with_state_registry()

    await harness.start()

    mark_ready(harness.state_proxy, reason="bus_harness: mark ready for test")

    hassette = typing.cast("Hassette", harness.hassette)
    bus = harness.bus

    try:
        yield harness, hassette, bus
    finally:
        await harness.stop()


@dataclass(frozen=True)
class ArmedHold:
    """One duration timer parked on ``HoldClock``: it resumes once the clock reaches ``deadline``."""

    deadline: float
    release: asyncio.Future[None]


class HoldClock:
    """Virtual clock for duration holds: a hold ends only when the test advances past its deadline.

    Replaces ``duration_timer.sleep_for_hold``, so a "must not fire" test can't be undone by the
    event loop stalling past a real hold, and a positive test doesn't spend real time waiting.
    A test that never advances relies on a cancel to end the hold; request the fixture with
    ``@pytest.mark.usefixtures("hold_clock")`` there.
    """

    def __init__(self) -> None:
        self.now = 0.0
        self.armed: list[ArmedHold] = []

    async def sleep(self, seconds: float) -> None:
        """Park the calling timer until ``advance`` reaches ``now + seconds``."""
        hold = ArmedHold(self.now + seconds, asyncio.get_running_loop().create_future())
        self.armed.append(hold)
        try:
            await hold.release
        finally:
            self.armed.remove(hold)

    def deadlines(self) -> list[float]:
        """Deadlines of the holds currently armed, in arming order."""
        return [hold.deadline for hold in self.armed]

    def advance(self, seconds: float) -> None:
        """Move the clock forward and release every armed hold whose deadline has been reached.

        Only holds already armed are released, so arm first: ``send_state_change`` returns once the
        bus has dispatched the event, which arms the timer. A hold armed later counts from the new time.
        """
        assert self.armed, "no hold is armed to advance; send the triggering event first"
        self.now += seconds
        for hold in self.armed:
            if hold.deadline <= self.now and not hold.release.done():
                hold.release.set_result(None)


@pytest.fixture
def hold_clock(monkeypatch: pytest.MonkeyPatch) -> HoldClock:
    """Drive duration holds from the test instead of the wall clock."""
    clock = HoldClock()
    monkeypatch.setattr(duration_timer, "sleep_for_hold", clock.sleep)
    return clock
