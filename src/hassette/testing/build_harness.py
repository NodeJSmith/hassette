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

    from hassette.config.config import HassetteConfig


@contextlib.asynccontextmanager
async def build_harness(harness: HassetteHarness) -> "AsyncIterator[HassetteHarness]":
    """Start and stop a HassetteHarness, restoring its config on exit.

    Settings changed on ``harness.config`` in the block are put back, then the config is reloaded from its sources.

    Safe in a test body and in a ``yield``-based fixture: the harness's stop runs from any Task.
    """
    snapshot = harness.config.model_copy(deep=True)
    try:
        await harness.start()
    except BaseException:
        # A failed start unwound itself, and a rejected one never touched the running root: nothing to stop.
        restore_config(harness.config, snapshot)
        raise
    try:
        yield harness
    finally:
        try:
            await harness.stop()
        finally:
            restore_config(harness.config, snapshot)


def restore_config(config: "HassetteConfig", snapshot: "HassetteConfig") -> None:
    """Put back every setting from ``snapshot``, which a reload alone wouldn't, then reload the app settings."""
    for name in type(config).model_fields:
        object.__setattr__(config, name, getattr(snapshot, name))
    config.reload()
