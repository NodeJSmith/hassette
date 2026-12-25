from hassette.exceptions import CommandNotSentError
from hassette.testing import AppTestHarness


async def simulate_outage(harness: AppTestHarness) -> None:
    # --8<-- [start:outcome]
    harness.api.set_outcome(
        "call_service", CommandNotSentError("not connected")
    )
    # --8<-- [end:outcome]
