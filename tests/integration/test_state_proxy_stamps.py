"""StateProxy ignores ``last_updated``: live events always apply, and a re-fetch always replaces the cache."""

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest

from hassette.core.state_proxy import StateProxy
from hassette.testing import make_full_state_change_event, make_light_state_dict
from tests.integration.state_proxy_helpers import build_state_proxy, cached_light_state


@pytest.fixture
async def state_proxy() -> AsyncIterator[StateProxy]:
    proxy = build_state_proxy()
    await proxy.on_initialize()
    yield proxy
    await proxy.on_shutdown()


async def test_fetched_state_replaces_cached_state_whatever_its_stamp(state_proxy: StateProxy) -> None:
    """A full re-fetch wins over the cached state, even when the cached ``last_updated`` is later."""
    state_proxy.states = {
        "light.kitchen": cached_light_state("light.kitchen", "off", last_updated="2024-01-01T00:00:05+00:00")
    }
    state_proxy.hassette.api.get_states_raw = AsyncMock(
        return_value=[make_light_state_dict("light.kitchen", "on", last_updated="2024-01-01T00:00:01+00:00")]
    )

    await state_proxy.load_cache()

    assert state_proxy.states["light.kitchen"]["state"] == "on"


@pytest.mark.parametrize(
    "new_stamp",
    [
        pytest.param("2024-01-01T00:00:05+00:00", id="equal_stamp"),
        pytest.param("2024-01-01T00:00:01+00:00", id="older_stamp"),
    ],
)
async def test_live_event_applies_whatever_its_stamp(state_proxy: StateProxy, new_stamp: str) -> None:
    """``last_updated`` doesn't gate the live path: the cache holds the last event received."""
    cached = cached_light_state("light.kitchen", "off", last_updated="2024-01-01T00:00:05+00:00")
    state_proxy.states = {"light.kitchen": cached}

    await state_proxy.apply_state_change(
        make_full_state_change_event(
            "light.kitchen", dict(cached), make_light_state_dict("light.kitchen", "on", last_updated=new_stamp)
        )
    )

    assert state_proxy.states["light.kitchen"]["state"] == "on"
