"""``build_harness`` — a Tier 1 async context manager, not a pytest fixture.

Split out from ``fixtures.py`` so importing this symbol (or any other Tier 1
symbol via ``hassette.testing``) doesn't require ``pytest`` to be installed.
Only ``event_capture`` is an actual ``@pytest.fixture`` function and needs
the ``pytest`` import.
"""

import contextlib
from typing import TYPE_CHECKING

from hassette.testing._harness import HassetteHarness

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


@contextlib.asynccontextmanager
async def build_harness(harness: HassetteHarness) -> "AsyncIterator[HassetteHarness]":
    """Start and stop a HassetteHarness, reloading config on exit.

    Safe to use directly inside a test body, but not to drive a ``yield``-based *fixture*:
    pytest-asyncio resumes fixture teardown in a different Task than the one that entered it.
    """
    try:
        await harness.start()
        yield harness
    finally:
        try:
            await harness.stop()
        finally:
            harness.config.reload()
