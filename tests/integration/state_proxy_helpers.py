"""Shared helpers for StateProxy integration tests (test_state_proxy*.py)."""

import asyncio
from collections.abc import Coroutine
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

from hassette.core.state_proxy import StateProxy
from hassette.events import HassStateDict, RawStateChangeEvent
from hassette.events.metadata import stamp_websocket_generation
from hassette.resources.lifecycle import mark_ready
from hassette.testing import make_light_state_dict
from hassette.testing._harness_resources import HarnessStateProxy
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS
from tests.support.mock_hassette import make_mock_hassette
from tests.support.web_mocks import configure_ready_websocket_mock

SYNC_WAIT_TIMEOUT = HANG_GUARD_TIMEOUT_SECONDS
"""Bound for deterministic gate/task waits in StateProxy tests: long enough for slow CI, short enough to fail fast."""


def build_state_proxy(*, poll: bool = False) -> StateProxy:
    """Build a StateProxy on a mock hassette; ``poll=False`` uses the harness's no-poll subclass."""
    hassette = make_mock_hassette(
        sealed=False,
        logging={"state_proxy": "DEBUG", "task_bucket": "DEBUG", "bus_service": "DEBUG"},
    )
    hassette.send_event = AsyncMock()
    hassette.api = Mock()
    hassette.api.get_states_raw = AsyncMock(return_value=[])
    hassette.websocket_service = Mock()
    configure_ready_websocket_mock(hassette.websocket_service, generation=1)
    proxy_cls = StateProxy if poll else HarnessStateProxy
    proxy = proxy_cls(hassette, parent=hassette)
    mark_ready(proxy.scheduler, reason="test scheduler ready")
    return proxy


def api_mock(proxy: StateProxy) -> Mock:
    """Return the proxy's Home Assistant API as the ``Mock`` that ``build_state_proxy`` installs."""
    return cast("Mock", proxy.hassette.api)


def ws_mock(proxy: StateProxy) -> Mock:
    """Return the proxy's websocket service as the ``Mock`` that ``build_state_proxy`` installs."""
    return cast("Mock", proxy.hassette.websocket_service)


def cached_light_state(entity_id: str, state: str, **kwargs: Any) -> HassStateDict:
    """Build a light state dict typed as a ``StateProxy.states`` cache entry."""
    return cast("HassStateDict", make_light_state_dict(entity_id, state, **kwargs))


def with_websocket_generation(event: RawStateChangeEvent, generation: int) -> RawStateChangeEvent:
    stamp_websocket_generation(event, generation)
    return event


def install_gated_snapshot(
    proxy: StateProxy,
    result: list[dict[str, object]] | None = None,
    error: Exception | None = None,
) -> tuple[asyncio.Event, asyncio.Event]:
    """Replace ``proxy``'s ``api.get_states_raw`` with a mock that blocks until the test releases it.

    Returns ``(entered, release)``: ``entered`` is set the moment the snapshot call starts — await it to
    know the call has begun. The call then blocks on ``release`` (call ``.set()`` to let it proceed) before
    returning ``result`` (default ``[]``) or raising ``error`` if given. If ``release`` is never set, the
    call blocks forever — useful for tests that assert on cancellation rather than completion.
    """
    entered = asyncio.Event()
    release = asyncio.Event()

    async def snapshot() -> list[dict[str, object]]:
        entered.set()
        await release.wait()
        if error is not None:
            raise error
        return result if result is not None else []

    proxy.hassette.api.get_states_raw = AsyncMock(side_effect=snapshot)
    return entered, release


async def initialize_into_gated_snapshot(
    proxy: StateProxy,
    result: list[dict[str, object]] | None = None,
    error: Exception | None = None,
) -> asyncio.Event:
    """Initialize ``proxy`` and return once its first snapshot call is blocked on the returned release event.

    ``result`` and ``error`` are what the call does once released, as in ``install_gated_snapshot``.
    """
    entered, release = install_gated_snapshot(proxy, result=result, error=error)
    await proxy.on_initialize()
    await asyncio.wait_for(entered.wait(), timeout=SYNC_WAIT_TIMEOUT)
    return release


async def start_gated_sync(
    proxy: StateProxy,
    sync: Coroutine[Any, Any, None],
    *,
    generation: int,
    result: list[dict[str, object]] | None = None,
    error: Exception | None = None,
) -> tuple[asyncio.Task[None], asyncio.Event]:
    """Run ``sync`` as a task and return once its snapshot call is blocked.

    ``sync`` is an un-awaited ``proxy`` call that loads a snapshot, and ``generation`` is the connected
    websocket generation it runs under. Returns the task and the event that releases the snapshot call;
    ``result`` and ``error`` are what the call does once released, as in ``install_gated_snapshot``.
    """
    entered, release = install_gated_snapshot(proxy, result=result, error=error)
    ws_mock(proxy).get_connected_generation.return_value = generation
    task = asyncio.create_task(sync)
    await asyncio.wait_for(entered.wait(), timeout=SYNC_WAIT_TIMEOUT)
    return task, release
