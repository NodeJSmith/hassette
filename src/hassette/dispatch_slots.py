"""The bus's limit on how many handlers run at once, leaving out the ones that are waiting.

Each dispatched delivery holds one ``DispatchSlot`` until its dispatch task ends. It gives the slot up while it waits
for its turn under the listener's execution mode, or for a ``Bus.wait_for`` match: a waiting delivery that kept its
slot could hold up the very event it waits for.

A ``wait_for`` in a task the handler started counts as waiting too, even while the handler does other work. The
alternative, counting such a handler, would block the event again once it awaits that task.
"""

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar


class DispatchSlots:
    """Counts the slots in use and makes new deliveries wait while ``limit`` or more are.

    ``asyncio.Semaphore`` doesn't fit because a slot that was given up is taken back without waiting, which can put
    ``in_use`` above ``limit``, by as many as were waiting. Waiting to take a slot back would hold a handler past its
    own ``wait_for`` timeout.
    """

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.in_use = 0
        self.has_free = asyncio.Event()
        """Set while ``full`` is False."""
        self.adjust(0)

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

    def adjust(self, delta: int) -> None:
        """Change ``in_use`` by ``delta`` and update ``has_free`` to match."""
        self.in_use += delta
        if self.full:
            self.has_free.clear()
        else:
            self.has_free.set()


class DispatchSlot:
    """One delivery's slot: in use from creation until ``close``, except while it is given up."""

    def __init__(self, slots: DispatchSlots) -> None:
        self.slots = slots
        self.waits = 0
        """Waits in progress. The slot is given up while there is at least one."""
        self.closed = False
        slots.adjust(1)

    def give_up(self) -> None:
        """Start a wait. Waits can overlap, so the slot is back in use once each has called ``take_back``."""
        self.waits += 1
        if self.waits == 1 and not self.closed:
            self.slots.adjust(-1)

    def take_back(self) -> None:
        """End a wait, without waiting for a free slot even when the limit is reached."""
        self.waits -= 1
        if self.waits == 0 and not self.closed:
            self.slots.adjust(1)

    def close(self) -> None:
        """Free the slot for good, whether or not it is given up. Later calls, by any task left running, do nothing."""
        if self.closed:
            return
        self.closed = True
        if self.waits == 0:
            self.slots.adjust(-1)


CURRENT_DISPATCH_SLOT: ContextVar[DispatchSlot | None] = ContextVar("CURRENT_DISPATCH_SLOT", default=None)
"""The slot of the delivery being handled in the current context, or ``None`` when it holds none.

Tasks and worker threads a handler starts inherit it. Framework code that spawns another handler's or job's run from
a caller's context clears it, so that run can't give up the caller's slot.
"""


@contextmanager
def without_dispatch_slot() -> Generator[None, None, None]:
    """Give up the current context's slot, if it has one, for the length of the block."""
    slot = CURRENT_DISPATCH_SLOT.get()
    if slot is None:
        yield
        return
    slot.give_up()
    try:
        yield
    finally:
        slot.take_back()
