"""A handler or job body that runs until cancelled, recording that it started and that it was cancelled."""

import asyncio


class CancelProbe:
    """Pass ``probe.run_until_cancelled`` as a handler or job; await ``started`` and check ``cancelled``."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def run_until_cancelled(self) -> None:
        """Set ``started``, then wait until cancelled, setting ``cancelled`` before re-raising."""
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


class UnwindProbe:
    """A handler or job body whose cancellation cleanup waits on ``cleanup_gate``, so it can be held mid-unwind.

    Pass ``probe.run_until_cancelled`` as a job, or call it from a handler. ``cleanup_ran`` is set once the gate
    opens and the cleanup finishes.
    """

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cleanup_gate = asyncio.Event()
        self.cleanup_ran = asyncio.Event()

    async def run_until_cancelled(self) -> None:
        """Set ``started``, wait until cancelled, then hold the unwind until ``cleanup_gate`` opens."""
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await self.cleanup_gate.wait()
            self.cleanup_ran.set()
            raise
