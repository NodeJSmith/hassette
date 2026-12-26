"""Tests for the bus's slot counting: giving a slot up, taking a slot back over the limit, and closing."""

import asyncio

from hassette.context import use
from hassette.dispatch_slots import CURRENT_DISPATCH_SLOT, DispatchSlots, without_dispatch_slot
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS


async def test_given_up_slot_lets_another_delivery_in() -> None:
    """Giving up the only slot wakes a waiting acquire."""
    slots = DispatchSlots(1)
    slot = await slots.acquire()
    waiting = asyncio.create_task(slots.acquire())
    await asyncio.sleep(0)
    assert not waiting.done()

    slot.give_up()

    await asyncio.wait_for(waiting, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert slots.in_use == 1


async def test_take_back_goes_over_the_limit_and_new_deliveries_wait_until_below_it() -> None:
    """Taking a slot back never waits; acquire waits until enough slots close."""
    slots = DispatchSlots(1)
    first = await slots.acquire()
    first.give_up()
    second = await slots.acquire()

    first.take_back()
    assert slots.in_use == 2

    waiting = asyncio.create_task(slots.acquire())
    first.close()
    await asyncio.sleep(0)
    assert not waiting.done(), "one slot is still in use, which is the limit"

    second.close()
    await asyncio.wait_for(waiting, timeout=HANG_GUARD_TIMEOUT_SECONDS)


async def test_overlapping_waits_take_the_slot_back_once() -> None:
    """Two waits in one handler give up one slot, and it comes back when both have ended."""
    slots = DispatchSlots(2)
    slot = await slots.acquire()

    slot.give_up()
    slot.give_up()
    assert slots.in_use == 0

    slot.take_back()
    assert slots.in_use == 0

    slot.take_back()
    assert slots.in_use == 1


async def test_close_while_given_up_frees_the_slot_once() -> None:
    """A slot closed during a wait stays free, whatever the task that was waiting does later."""
    slots = DispatchSlots(1)
    slot = await slots.acquire()
    slot.give_up()

    slot.close()
    slot.close()
    slot.take_back()
    assert slots.in_use == 0

    slot.give_up()
    assert slots.in_use == 0


async def test_two_waiting_acquires_share_one_freed_slot() -> None:
    """Freeing one slot lets exactly one of two waiting acquires through."""
    slots = DispatchSlots(1)
    slot = await slots.acquire()
    waiting = [asyncio.create_task(slots.acquire()) for _ in range(2)]
    await asyncio.sleep(0)

    slot.close()
    done, _pending = await asyncio.wait(
        waiting, timeout=HANG_GUARD_TIMEOUT_SECONDS, return_when=asyncio.FIRST_COMPLETED
    )

    assert len(done) == 1
    assert slots.in_use == 1
    done.pop().result().close()
    await asyncio.wait_for(asyncio.gather(*waiting), timeout=HANG_GUARD_TIMEOUT_SECONDS)


async def test_without_dispatch_slot_takes_the_slot_back_after_an_error() -> None:
    """The block's slot comes back even when the wait raises, and outside a dispatch it does nothing."""
    with without_dispatch_slot():
        pass

    slots = DispatchSlots(1)
    with use(CURRENT_DISPATCH_SLOT, await slots.acquire()):
        try:
            with without_dispatch_slot():
                assert slots.in_use == 0
                raise TimeoutError
        except TimeoutError:
            assert slots.in_use == 1
