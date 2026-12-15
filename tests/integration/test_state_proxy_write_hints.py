"""StateProxy's own-write hints: the own-write mark, delete eviction, and the fresh-only read."""

from typing import TYPE_CHECKING, cast

import pytest

from hassette.core.state_proxy import StateProxy
from hassette.core.state_proxy_sync import StateCacheFreshness
from hassette.testing import make_full_state_change_event, make_light_state_dict
from tests.integration.state_proxy_helpers import cached_light_state

if TYPE_CHECKING:
    from hassette.events import HassStateDict

OLDER = "2024-01-01T00:00:00+00:00"
NEWER = "2024-01-01T00:00:10+00:00"
NEWEST = "2024-01-01T00:00:20+00:00"


async def apply_event(state_proxy: StateProxy, entity_id: str, last_updated: str) -> None:
    """Apply the ``state_changed`` event whose new state carries ``last_updated``."""
    new_state = make_light_state_dict(entity_id, "on", last_updated=last_updated)
    await state_proxy.apply_state_change(make_full_state_change_event(entity_id, None, new_state))


async def test_own_write_is_never_stored_in_the_cache(state_proxy: StateProxy) -> None:
    reply = cached_light_state("light.kitchen", "on", last_updated=NEWER)

    assert state_proxy.note_own_write("light.kitchen", reply) is True

    assert "light.kitchen" not in state_proxy.states
    assert state_proxy.get_fresh_state("light.kitchen") is None


async def test_cached_entry_older_than_an_own_write_is_a_miss_until_its_event_lands(state_proxy: StateProxy) -> None:
    older = cached_light_state("light.kitchen", "on", last_updated=OLDER)
    state_proxy.states["light.kitchen"] = older
    assert state_proxy.get_fresh_state("light.kitchen") is older

    state_proxy.note_own_write("light.kitchen", cached_light_state("light.kitchen", "on", last_updated=NEWER))
    assert state_proxy.get_fresh_state("light.kitchen") is None

    await apply_event(state_proxy, "light.kitchen", NEWER)
    assert state_proxy.get_fresh_state("light.kitchen") is state_proxy.states["light.kitchen"]


async def test_cached_entry_without_last_updated_counts_as_older_than_an_own_write(state_proxy: StateProxy) -> None:
    state_proxy.states["light.kitchen"] = cast(
        "HassStateDict", {k: v for k, v in cached_light_state("light.kitchen", "on").items() if k != "last_updated"}
    )

    state_proxy.note_own_write("light.kitchen", cached_light_state("light.kitchen", "on", last_updated=NEWER))

    assert state_proxy.get_fresh_state("light.kitchen") is None


async def test_burst_event_for_an_older_write_does_not_make_the_cache_fresh(state_proxy: StateProxy) -> None:
    """Writes A then B recorded; A's delayed event steps the cache back, and it stays a miss until B's lands."""
    state_proxy.states["light.kitchen"] = cached_light_state("light.kitchen", "on", last_updated=OLDER)
    state_proxy.note_own_write("light.kitchen", cached_light_state("light.kitchen", "on", last_updated=NEWER))
    state_proxy.note_own_write("light.kitchen", cached_light_state("light.kitchen", "on", last_updated=NEWEST))

    await apply_event(state_proxy, "light.kitchen", NEWER)
    assert state_proxy.get_fresh_state("light.kitchen") is None

    await apply_event(state_proxy, "light.kitchen", NEWEST)
    assert state_proxy.get_fresh_state("light.kitchen") is not None


async def test_own_write_mark_keeps_the_newest_reply(state_proxy: StateProxy) -> None:
    """A reply recorded out of order never lowers the mark."""
    state_proxy.note_own_write("light.kitchen", cached_light_state("light.kitchen", "on", last_updated=NEWEST))
    state_proxy.note_own_write("light.kitchen", cached_light_state("light.kitchen", "on", last_updated=NEWER))
    state_proxy.states["light.kitchen"] = cached_light_state("light.kitchen", "on", last_updated=NEWER)

    assert state_proxy.get_fresh_state("light.kitchen") is None


@pytest.mark.parametrize("freshness", [StateCacheFreshness.STALE, StateCacheFreshness.UNAVAILABLE])
async def test_get_fresh_state_misses_when_the_cache_is_not_fresh(
    state_proxy: StateProxy, freshness: StateCacheFreshness
) -> None:
    state_proxy.states["light.kitchen"] = cached_light_state("light.kitchen", "on", last_updated=OLDER)
    state_proxy._cache_freshness = freshness

    assert state_proxy.get_fresh_state("light.kitchen") is None


async def test_malformed_replies_leave_the_entity_unconfirmed_and_warn(
    state_proxy: StateProxy, caplog: pytest.LogCaptureFixture
) -> None:
    cached = cached_light_state("light.kitchen", "on", last_updated=OLDER)
    state_proxy.states["light.kitchen"] = cached
    with_last_updated = cached_light_state("light.kitchen", "on", last_updated=NEWER)
    without_last_updated = {k: v for k, v in with_last_updated.items() if k != "last_updated"}

    assert state_proxy.note_own_write("light.kitchen", ["not", "a", "state"]) is False
    assert state_proxy.note_own_write("light.kitchen", without_last_updated) is False
    assert state_proxy.note_own_write("light.kitchen", {**with_last_updated, "last_updated": "garbage"}) is False

    assert state_proxy.get_fresh_state("light.kitchen") is None, "the write can't be ordered against the cache"
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any("not a state dict" in m for m in warnings)
    assert sum("no parsable last_updated" in m for m in warnings) == 2


async def test_fresh_state_reads_only_a_fresh_cache(state_proxy: StateProxy) -> None:
    cached = cached_light_state("light.kitchen", "on")
    state_proxy.states["light.kitchen"] = cached
    assert state_proxy.get_fresh_state("light.kitchen") is cached

    await state_proxy.on_disconnect()

    assert state_proxy.get_fresh_state("light.kitchen") is None
    assert state_proxy.get_state("light.kitchen") is cached


async def test_deleted_entity_is_evicted_from_a_fresh_cache(state_proxy: StateProxy) -> None:
    state_proxy.states["light.kitchen"] = cached_light_state("light.kitchen", "on")

    assert await state_proxy.evict_deleted_entity("light.kitchen") is True
    assert "light.kitchen" not in state_proxy.states
    assert await state_proxy.evict_deleted_entity("light.kitchen") is False


async def test_evict_keeps_the_own_write_mark(state_proxy: StateProxy) -> None:
    state_proxy.note_own_write("light.kitchen", cached_light_state("light.kitchen", "on", last_updated=NEWEST))
    await state_proxy.evict_deleted_entity("light.kitchen")

    state_proxy.states["light.kitchen"] = cached_light_state("light.kitchen", "on", last_updated=OLDER)
    assert state_proxy.get_fresh_state("light.kitchen") is None

    await apply_event(state_proxy, "light.kitchen", NEWEST)
    assert state_proxy.get_fresh_state("light.kitchen") is state_proxy.states["light.kitchen"]


async def test_late_reply_after_a_delete_creates_no_entry(state_proxy: StateProxy) -> None:
    state_proxy.states["light.kitchen"] = cached_light_state("light.kitchen", "on", last_updated=OLDER)
    await state_proxy.evict_deleted_entity("light.kitchen")

    state_proxy.note_own_write("light.kitchen", cached_light_state("light.kitchen", "on", last_updated=NEWER))

    assert "light.kitchen" not in state_proxy.states
    assert state_proxy.get_fresh_state("light.kitchen") is None


async def test_deleted_entity_is_not_evicted_from_a_stale_cache(state_proxy: StateProxy) -> None:
    cached = cached_light_state("light.kitchen", "on")
    state_proxy.states["light.kitchen"] = cached
    await state_proxy.on_disconnect()

    assert await state_proxy.evict_deleted_entity("light.kitchen") is False
    assert state_proxy.states["light.kitchen"] is cached


async def test_removal_event_keeps_the_own_write_mark(state_proxy: StateProxy) -> None:
    """A removal event can land after later writes recreated the entity, so it must not drop their mark."""
    state_proxy.states["light.kitchen"] = cached_light_state("light.kitchen", "on", last_updated=OLDER)
    state_proxy.note_own_write("light.kitchen", cached_light_state("light.kitchen", "on", last_updated=NEWEST))
    removed = make_light_state_dict("light.kitchen", "on", last_updated=OLDER)
    await state_proxy.apply_state_change(make_full_state_change_event("light.kitchen", removed, None))

    await apply_event(state_proxy, "light.kitchen", NEWER)
    assert state_proxy.get_fresh_state("light.kitchen") is None

    await apply_event(state_proxy, "light.kitchen", NEWEST)
    assert state_proxy.get_fresh_state("light.kitchen") is state_proxy.states["light.kitchen"]


async def test_shutdown_clears_the_own_write_marks(state_proxy: StateProxy) -> None:
    state_proxy.note_own_write("light.kitchen", cached_light_state("light.kitchen", "on", last_updated=NEWEST))
    await state_proxy.on_shutdown()
    await state_proxy.on_initialize()
    state_proxy._cache_freshness = StateCacheFreshness.FRESH

    state_proxy.states["light.kitchen"] = cached_light_state("light.kitchen", "on", last_updated=OLDER)

    assert state_proxy.get_fresh_state("light.kitchen") is state_proxy.states["light.kitchen"]


async def test_write_sent_is_a_miss_until_its_reply_is_recorded_and_the_cache_catches_up(
    state_proxy: StateProxy,
) -> None:
    state_proxy.states["light.kitchen"] = cached_light_state("light.kitchen", "on", last_updated=OLDER)

    state_proxy.note_write_sent("light.kitchen")
    assert state_proxy.get_fresh_state("light.kitchen") is None

    await apply_event(state_proxy, "light.kitchen", NEWEST)
    assert state_proxy.get_fresh_state("light.kitchen") is None, "an event alone doesn't confirm a write"

    state_proxy.note_own_write("light.kitchen", cached_light_state("light.kitchen", "on", last_updated=NEWER))
    assert state_proxy.get_fresh_state("light.kitchen") is state_proxy.states["light.kitchen"]


async def test_write_sent_after_a_recorded_reply_is_unconfirmed_again(state_proxy: StateProxy) -> None:
    state_proxy.states["light.kitchen"] = cached_light_state("light.kitchen", "on", last_updated=NEWER)
    state_proxy.note_own_write("light.kitchen", cached_light_state("light.kitchen", "on", last_updated=NEWER))
    assert state_proxy.get_fresh_state("light.kitchen") is not None

    state_proxy.note_write_sent("light.kitchen")

    assert state_proxy.get_fresh_state("light.kitchen") is None


async def test_malformed_reply_after_a_recorded_one_makes_the_entity_unconfirmed(state_proxy: StateProxy) -> None:
    state_proxy.states["light.kitchen"] = cached_light_state("light.kitchen", "on", last_updated=NEWER)
    state_proxy.note_own_write("light.kitchen", cached_light_state("light.kitchen", "on", last_updated=NEWER))

    assert state_proxy.note_own_write("light.kitchen", ["unexpected"]) is False

    assert state_proxy.get_fresh_state("light.kitchen") is None
