from unittest.mock import AsyncMock

from hassette.exceptions import CommandNotSentError
from hassette.testing import AppTestHarness


async def simulate_outage(harness: AppTestHarness) -> None:
    # --8<-- [start:mock]
    harness.api.call_service = AsyncMock(
        side_effect=CommandNotSentError("not connected")
    )
    # --8<-- [end:mock]
