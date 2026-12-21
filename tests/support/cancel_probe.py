"""A handler or job body that runs until cancelled, recording that it started and that it was cancelled."""

import asyncio


class CancelProbe:
    """Pass ``probe.run_until_cancelled`` as a handler or job; await ``started`` and check ``cancelled``."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def run_until_cancelled(self) -> None:
        """Set ``started``, then wait until cancelled, running ``on_cancelled`` before re-raising."""
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await self.on_cancelled()
            raise

    async def on_cancelled(self) -> None:
        """Record the cancellation in ``cancelled``."""
        self.cancelled.set()


class UnwindProbe(CancelProbe):
    """A ``CancelProbe`` whose cancellation cleanup waits on ``cleanup_gate``, so it can be held mid-unwind.

    ``cleanup_started`` is set once the cancellation reaches the cleanup, and ``cleanup_ran`` once the gate opens
    and the cleanup finishes. A second cancellation during the held cleanup ends the run without setting
    ``cleanup_ran``.
    """

    def __init__(self) -> None:
        super().__init__()
        self.cleanup_started = asyncio.Event()
        self.cleanup_gate = asyncio.Event()
        self.cleanup_ran = asyncio.Event()

    async def on_cancelled(self) -> None:
        """Hold the unwind until ``cleanup_gate`` opens."""
        self.cleanup_started.set()
        await self.cleanup_gate.wait()
        self.cancelled.set()
        self.cleanup_ran.set()
