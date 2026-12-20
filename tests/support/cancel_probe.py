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
