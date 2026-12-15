"""StateProxy's own-write hints: the ``set_state`` reply write-back, delete eviction, and the fresh-only read."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from hassette.core.state_proxy import StateProxy
from hassette.core.state_proxy_sync import StateCacheFreshness
from hassette.core.state_proxy_write_hints import WriteReplyOutcome
from hassette.models.states import LightState
from hassette.state_manager.state_manager import DomainStates
from hassette.testing import make_full_state_change_event, make_light_state_dict
from tests.integration.state_proxy_helpers import api_mock, cached_light_state, gated_get_states_raw_factory

OLDER = "2024-01-01T00:00:00+00:00"
NEWER = "2024-01-01T00:00:10+00:00"
SYNC_WAIT_TIMEOUT = 1.0
"""Bound for the gated poll sync below: long enough for slow CI, short enough to fail fast on a hang."""


async def test_write_reply_replaces_an_older_entry_and_domain_states_reads_it(state_proxy: StateProxy) -> None:
    """A newer reply is stored as a copy, and a typed read made before it reconverts to the reply."""
    state_proxy.states["light.kitchen"] = cached_light_state("light.kitchen", "on", brightness=10, last_updated=OLDER)
    lights = DomainStates[LightState](state_proxy, LightState)
    assert lights["light.kitchen"].attributes.brightness == 10
    reply = cached_light_state("light.kitchen", "on", brightness=200, last_updated=NEWER)

    outcome = await state_proxy.store_write_reply(reply["entity_id"], reply)

    assert outcome == WriteReplyOutcome.STORED
    assert state_proxy.states["light.kitchen"] == reply
    assert state_proxy.states["light.kitchen"] is not reply
    assert lights["light.kitchen"].attributes.brightness == 200


async def test_write_reply_for_an_absent_entity_is_stored(state_proxy: StateProxy) -> None:
    reply = cached_light_state("light.new", "on", last_updated=NEWER)

    assert await state_proxy.store_write_reply(reply["entity_id"], reply) == WriteReplyOutcome.STORED
    assert state_proxy.states["light.new"] == reply


@pytest.mark.parametrize("freshness", [StateCacheFreshness.STALE, StateCacheFreshness.UNAVAILABLE])
async def test_write_reply_is_not_stored_unless_the_cache_is_fresh(
    state_proxy: StateProxy, freshness: StateCacheFreshness
) -> None:
    cached = cached_light_state("light.kitchen", "on", last_updated=OLDER)
    state_proxy.states["light.kitchen"] = cached
    state_proxy._cache_freshness = freshness

    outcome = await state_proxy.store_write_reply(
        "light.kitchen", cached_light_state("light.kitchen", "off", last_updated=NEWER)
    )

    assert outcome == WriteReplyOutcome.NOT_FRESH
    assert state_proxy.states["light.kitchen"] is cached


@pytest.mark.parametrize("cached_updated", [NEWER, "2024-01-01T00:00:20+00:00"], ids=["same", "newer"])
async def test_write_reply_does_not_replace_a_same_or_newer_entry(state_proxy: StateProxy, cached_updated: str) -> None:
    cached = cached_light_state("light.kitchen", "on", last_updated=cached_updated)
    state_proxy.states["light.kitchen"] = cached

    outcome = await state_proxy.store_write_reply(
        "light.kitchen", cached_light_state("light.kitchen", "off", last_updated=NEWER)
    )

    assert outcome == WriteReplyOutcome.NOT_NEWER
    assert state_proxy.states["light.kitchen"] is cached


async def test_write_reply_without_last_updated_is_not_stored(state_proxy: StateProxy) -> None:
    reply = cached_light_state("light.kitchen", "on")
    del reply["last_updated"]

    assert await state_proxy.store_write_reply(reply["entity_id"], reply) == WriteReplyOutcome.MALFORMED
    assert "light.kitchen" not in state_proxy.states


async def test_fresh_state_reads_only_a_fresh_cache(state_proxy: StateProxy) -> None:
    cached = cached_light_state("light.kitchen", "on")
    state_proxy.states["light.kitchen"] = cached
    assert state_proxy.get_fresh_state("light.kitchen") is cached

    await state_proxy.on_disconnect()

    assert state_proxy.get_fresh_state("light.kitchen") is None
    assert state_proxy.get_state("light.kitchen") is cached


async def test_write_reply_that_is_not_a_dict_is_not_stored_and_warns(
    state_proxy: StateProxy, caplog: pytest.LogCaptureFixture
) -> None:
    outcome = await state_proxy.store_write_reply("light.kitchen", ["not", "a", "state"])

    assert outcome == WriteReplyOutcome.MALFORMED
    assert "light.kitchen" not in state_proxy.states
    assert any(r.levelname == "WARNING" and "not a state dict" in r.getMessage() for r in caplog.records)


async def test_deleted_entity_is_evicted_from_a_fresh_cache(state_proxy: StateProxy) -> None:
    state_proxy.states["light.kitchen"] = cached_light_state("light.kitchen", "on")

    assert await state_proxy.evict_deleted_entity("light.kitchen") is True
    assert "light.kitchen" not in state_proxy.states
    assert await state_proxy.evict_deleted_entity("light.kitchen") is False


async def test_deleted_entity_is_not_evicted_from_a_stale_cache(state_proxy: StateProxy) -> None:
    cached = cached_light_state("light.kitchen", "on")
    state_proxy.states["light.kitchen"] = cached
    await state_proxy.on_disconnect()

    assert await state_proxy.evict_deleted_entity("light.kitchen") is False
    assert state_proxy.states["light.kitchen"] is cached


async def test_echo_of_a_stored_reply_replaces_it(state_proxy: StateProxy) -> None:
    """The echo carries the reply's last_updated, so it applies and the cache holds the event's own dict."""
    reply = cached_light_state("light.kitchen", "on", brightness=200, last_updated=NEWER)
    await state_proxy.store_write_reply("light.kitchen", reply)
    echo = make_light_state_dict("light.kitchen", "on", brightness=200, last_updated=NEWER)

    await state_proxy.apply_state_change(make_full_state_change_event("light.kitchen", None, echo))

    assert state_proxy.states["light.kitchen"] is echo


async def test_stored_reply_is_not_journaled_and_a_sync_over_it_converges_to_the_echo(
    state_proxy: StateProxy,
) -> None:
    """A poll sync whose fetch predates the write commits over the stored reply; the journaled echo restores it."""
    assert state_proxy._bootstrap_task is not None
    await asyncio.wait_for(state_proxy._bootstrap_task, timeout=SYNC_WAIT_TIMEOUT)
    fetched = make_light_state_dict("light.kitchen", "on", brightness=1, last_updated=OLDER)
    entered, release, gated = gated_get_states_raw_factory(result=[fetched])
    api_mock(state_proxy).get_states_raw = AsyncMock(side_effect=gated)
    poll_task = asyncio.create_task(state_proxy.load_cache())
    await asyncio.wait_for(entered.wait(), timeout=SYNC_WAIT_TIMEOUT)

    reply = cached_light_state("light.kitchen", "on", brightness=200, last_updated=NEWER)
    assert await state_proxy.store_write_reply("light.kitchen", reply) == WriteReplyOutcome.STORED
    assert state_proxy._active_sync is not None
    assert state_proxy._active_sync.journal == []

    echo = make_light_state_dict("light.kitchen", "on", brightness=200, last_updated=NEWER)
    await state_proxy.apply_state_change(make_full_state_change_event("light.kitchen", None, echo))
    release.set()
    await asyncio.wait_for(poll_task, timeout=SYNC_WAIT_TIMEOUT)

    assert state_proxy.states["light.kitchen"] is echo
