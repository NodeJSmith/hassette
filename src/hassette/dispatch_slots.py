"""The bus's limit on how many handlers run at once, counting only handlers that are really running.

Each dispatched delivery holds one ``DispatchSlot`` until its dispatch task ends. While it only waits, for a
``Bus.wait_for`` match or for its turn in a ``queued`` listener's line, its slot is given up: a waiting handler
that kept its slot could hold up the very event it waits for.
"""

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar


class DispatchSlots:
    """Counts the slots in use, up to ``limit``.

    ``asyncio.Semaphore`` doesn't fit because a slot that was given up is taken back without waiting, which can put
    ``in_use`` above ``limit`` for a while. New deliveries then wait until it drops below again. Waiting to take a
    slot back would hold a handler past its own ``wait_for`` timeout.
    """

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.in_use = 0
        self.has_free = asyncio.Event()
        self.count(0)

    @property
    def full(self) -> bool:
        """Whether ``acquire`` would wait. When False, ``acquire`` returns without suspending."""
        return self.in_use >= self.limit

    async def acquire(self) -> "DispatchSlot":
        """Wait for a free slot and take it; the caller ends it with ``DispatchSlot.close``."""
        # Rechecked after each wake: another caller can take the slot before this one resumes.
        while self.full:
            await self.has_free.wait()
        return DispatchSlot(self)

    def count(self, change: int) -> None:
        """Add ``change`` to the slots in use and wake waiting ``acquire`` calls if one is free."""
        self.in_use += change
        if self.full:
            self.has_free.clear()
        else:
            self.has_free.set()


class DispatchSlot:
    """One delivery's slot: in use from creation until ``close``, except between ``pause`` and ``resume``."""

    def __init__(self, slots: DispatchSlots) -> None:
        self.slots = slots
        self.pauses = 0
        self.closed = False
        slots.count(1)

    def pause(self) -> None:
        """Give the slot up until the matching ``resume``. Pauses nest: only the last ``resume`` takes it back."""
        self.pauses += 1
        if self.pauses == 1 and not self.closed:
            self.slots.count(-1)

    def resume(self) -> None:
        """End one ``pause``, taking the slot back at once even when the limit is reached."""
        self.pauses -= 1
        if self.pauses == 0 and not self.closed:
            self.slots.count(1)

    def close(self) -> None:
        """Free the slot for good. A task the handler left running can still pause and resume it, to no effect."""
        if self.closed:
            return
        self.closed = True
        if self.pauses == 0:
            self.slots.count(-1)


CURRENT_DISPATCH_SLOT: ContextVar[DispatchSlot | None] = ContextVar("CURRENT_DISPATCH_SLOT", default=None)
"""The slot of the delivery whose handler is running in the current context, or ``None`` outside a dispatch.

Tasks and worker threads a handler starts inherit it, so a ``wait_for`` in one of them pauses the handler's slot too.
"""


@contextmanager
def pause_dispatch_slot() -> Generator[None, None, None]:
    """Give up the current context's slot, if it has one, for the length of the block."""
    slot = CURRENT_DISPATCH_SLOT.get()
    if slot is None:
        yield
        return
    slot.pause()
    try:
        yield
    finally:
        slot.resume()
