"""Unit tests for where Api.set_state gets the current attributes it merges under the caller's.

A FRESH cache hit merges from the state cache and sends one POST. A miss, a cache that isn't FRESH, or no
state proxy at all reads the entity once with a suppressed GET; a 404 there means no current attributes, and
the POST creates the entity. A write marks its entity before it is sent; a usable reply replaces the mark with
its ``last_updated``, so a following write reads the entity again until the cache has applied the first write's
``state_changed`` event. A failed or unusable reply leaves the mark unconfirmed. The reply itself is never
stored in the cache.
"""

from http import HTTPStatus
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock, call

import pytest

from hassette.api.api import Api
from hassette.core.state_proxy_sync import StateCacheFreshness
from hassette.exceptions import EntityNotFoundError, ResponseLostError
from hassette.testing import make_full_state_change_event, make_state_dict
from tests.unit.conftest import (
    FakeHomeAssistant,
    accept_state_events,
    api_state_proxy,
    as_async_mock,
    json_response,
    make_api,
    rest_by_method,
)

if TYPE_CHECKING:
    from hassette.events import HassStateDict


T0 = "2024-01-01T00:00:00+00:00"
T1 = "2024-01-01T00:00:01+00:00"
T2 = "2024-01-01T00:00:02+00:00"


def expected_get_then_post(attributes: dict[str, Any]) -> list[Any]:
    """The requests ``set_state("sensor.test", "on", ...)`` sends when the cache can't answer: a GET, then the POST."""
    return [
        call("GET", "states/sensor.test", suppress_error_message=True),
        call("POST", "states/sensor.test", data={"state": "on", "attributes": attributes}),
    ]


async def set_state_answering_get(api: Api, attributes: dict[str, Any], *, get: object) -> list[Any]:
    """Run ``set_state("sensor.test", "on", attributes)`` with the GET answered by ``get``; return the requests sent."""
    api.rest_request = rest_by_method(get=get, post=on_reply())
    await api.set_state("sensor.test", "on", attributes)
    return as_async_mock(api.rest_request).await_args_list


def seed(api: Api, state: dict[str, Any]) -> "HassStateDict":
    """Put ``state`` in the api's state cache, as an applied ``state_changed`` event would."""
    entry = cast("HassStateDict", state)
    api_state_proxy(api).states[entry["entity_id"]] = entry
    return entry


def on_reply() -> AsyncMock:
    """A POST response carrying ``sensor.test`` turned on."""
    return json_response(make_state_dict("sensor.test", "on"))


async def test_fresh_cache_hit_merges_from_the_cache_with_one_post() -> None:
    api = make_api()
    proxy = api_state_proxy(api)
    cached = seed(api, make_state_dict("sensor.test", "off", attributes={"a": 1, "b": 2}))
    reply = make_state_dict("sensor.test", "on", attributes={"a": 9, "b": 2})
    api.rest_request = rest_by_method(post=json_response(reply))

    result = await api.set_state("sensor.test", "on", {"a": 9})

    assert as_async_mock(api.rest_request).await_args_list == [
        call("POST", "states/sensor.test", data={"state": "on", "attributes": {"a": 9, "b": 2}}),
    ]
    assert result == reply
    assert cached["attributes"] == {"a": 1, "b": 2}, "the merge must not mutate the cache's dict"
    assert proxy.states["sensor.test"] is cached, "the reply is not stored in the cache"


async def test_cache_miss_posts_only_caller_attributes_after_a_404() -> None:
    """A miss reads the entity; a 404 doesn't escape, and the POST carries only the caller's attributes."""
    api = make_api()
    requests = await set_state_answering_get(api, {"a": 1}, get=EntityNotFoundError("gone"))

    assert requests == expected_get_then_post({"a": 1})


async def test_cache_miss_merges_with_the_entity_read_once() -> None:
    """A cache miss merges with the attributes the read returns."""
    api = make_api()
    get_resp = json_response(make_state_dict("sensor.test", "off", attributes={"a": 1, "b": 2}))
    api.rest_request = rest_by_method(get=get_resp, post=on_reply())

    await api.set_state("sensor.test", "on", {"a": 9})

    assert as_async_mock(api.rest_request).await_args_list == expected_get_then_post({"a": 9, "b": 2})


@pytest.mark.parametrize("freshness", [StateCacheFreshness.STALE, StateCacheFreshness.UNAVAILABLE])
async def test_cache_that_is_not_fresh_is_not_merged_from(freshness: StateCacheFreshness) -> None:
    """A stale cached entry is ignored: the GET's attributes are merged, not the cache's."""
    api = make_api()
    api_state_proxy(api)._cache_freshness = freshness
    seed(api, make_state_dict("sensor.test", "off", attributes={"old": True}))
    get_resp = json_response(make_state_dict("sensor.test", "off", attributes={"new": True}))
    requests = await set_state_answering_get(api, {"a": 1}, get=get_resp)

    assert requests == expected_get_then_post({"new": True, "a": 1})


async def test_reply_is_not_stored_in_the_cache() -> None:
    api = make_api()
    reply = make_state_dict("sensor.test", "on", attributes={"a": 1})
    api.rest_request = rest_by_method(get=EntityNotFoundError("gone"), post=json_response(reply))

    await api.set_state("sensor.test", "on", {"a": 1})

    assert "sensor.test" not in api_state_proxy(api).states


async def test_failed_post_leaves_the_entity_unconfirmed() -> None:
    """A write that raised may have applied, so the next write reads the entity instead of trusting the cache."""
    api = make_api()
    seed(api, make_state_dict("sensor.test", "off", last_updated=T0))
    api.rest_request = rest_by_method(post=RuntimeError("boom"))

    with pytest.raises(RuntimeError, match="boom"):
        await api.set_state("sensor.test", "on")

    assert api_state_proxy(api).get_fresh_state("sensor.test") is None


async def test_without_a_state_proxy_the_entity_is_read_and_no_write_is_noted() -> None:
    api = make_api()
    cast("MagicMock", api.hassette.try_state_proxy).return_value = None
    requests = await set_state_answering_get(api, {"a": 1}, get=EntityNotFoundError("gone"))

    assert [c.args[0] for c in requests] == ["GET", "POST"]


def serve_writes(replies: list[dict[str, Any]], *, get: dict[str, Any] | None = None) -> AsyncMock:
    """A ``rest_request`` mock: each POST answers the next of ``replies``; a GET answers ``get`` (404 if None)."""
    queue = iter(replies)

    async def respond(method: str, *_args: Any, **_kwargs: Any) -> AsyncMock:
        if method == "POST":
            return json_response(next(queue))
        if get is None:
            raise EntityNotFoundError("gone")
        return json_response(get)

    return AsyncMock(side_effect=respond)


FIRST_REPLY = make_state_dict("sensor.test", "on", attributes={"a": 1, "b": 2}, last_updated=T1)
SECOND_REPLY = make_state_dict("sensor.test", "on", attributes={"a": 9, "b": 2}, last_updated=T2)


async def test_back_to_back_writes_read_the_entity_before_the_first_event_lands() -> None:
    """The cached entry predates the first write's reply, so the second write GETs rather than losing ``b``."""
    api = make_api()
    seed(api, make_state_dict("sensor.test", "off", attributes={}, last_updated=T0))
    api.rest_request = serve_writes([FIRST_REPLY, SECOND_REPLY], get=FIRST_REPLY)

    await api.set_state("sensor.test", "on", {"a": 1, "b": 2})
    await api.set_state("sensor.test", "on", {"a": 9})

    requests = as_async_mock(api.rest_request).await_args_list
    assert [c.args[0] for c in requests] == ["POST", "GET", "POST"]
    assert requests[2].kwargs["data"]["attributes"] == {"a": 9, "b": 2}


async def test_write_after_the_event_lands_skips_the_read() -> None:
    """Once the cache holds an entry as new as the last reply, the next write is one POST again."""
    api = make_api()
    seed(api, make_state_dict("sensor.test", "off", attributes={}, last_updated=T0))
    api.rest_request = serve_writes([FIRST_REPLY, SECOND_REPLY])

    await api.set_state("sensor.test", "on", {"a": 1, "b": 2})
    seed(api, FIRST_REPLY)  # the first write's state_changed event is applied
    await api.set_state("sensor.test", "on", {"a": 9})

    requests = as_async_mock(api.rest_request).await_args_list
    assert [c.args[0] for c in requests] == ["POST", "POST"]
    assert requests[1].kwargs["data"]["attributes"] == {"a": 9, "b": 2}


async def test_delete_then_a_late_reply_leaves_no_entry_and_the_next_write_reads() -> None:
    api = make_api()
    proxy = api_state_proxy(api)
    seed(api, make_state_dict("sensor.test", "on", attributes={"stale": True}, last_updated=T0))
    api.rest_request = rest_by_method(
        delete=MagicMock(status=HTTPStatus.NO_CONTENT),
        get=EntityNotFoundError("gone"),
        post=json_response(make_state_dict("sensor.test", "on", attributes={"a": 1})),
    )

    in_flight = proxy.note_write_sent("sensor.test")  # a set_state sent before the delete
    await api.delete_entity("sensor.test")
    assert proxy.note_own_write("sensor.test", FIRST_REPLY, in_flight) is False  # its reply lands after
    await api.set_state("sensor.test", "on", {"a": 1})

    assert "sensor.test" not in proxy.states
    assert as_async_mock(api.rest_request).await_args_list == [
        call("DELETE", "states/sensor.test", data=None),
        *expected_get_then_post({"a": 1}),
    ]


async def test_reply_to_a_write_sent_before_a_delete_does_not_lift_the_deletes_guard() -> None:
    """A superseded reply, then that write's event, must not let the next write merge the deleted attributes."""
    api = make_api()
    proxy = accept_state_events(api)
    old = make_state_dict("sensor.test", "on", attributes={"gone": True}, last_updated=T0)
    seed(api, old)
    applied = make_state_dict("sensor.test", "on", attributes={"gone": True, "a": 1}, last_updated=T1)
    api.rest_request = rest_by_method(
        delete=MagicMock(status=HTTPStatus.NO_CONTENT),
        get=EntityNotFoundError("gone"),
        post=json_response(make_state_dict("sensor.test", "on", attributes={"c": 3}, last_updated=T2)),
    )

    in_flight = proxy.note_write_sent("sensor.test")  # set_state A, sent before the delete; HA applies it
    await api.delete_entity("sensor.test")
    proxy.note_own_write("sensor.test", applied, in_flight)  # A's reply lands after the delete
    await proxy.apply_state_change(make_full_state_change_event("sensor.test", old, applied))  # then A's event
    await api.set_state("sensor.test", "on", {"c": 3})

    assert [c.args[0] for c in as_async_mock(api.rest_request).await_args_list] == ["DELETE", "GET", "POST"]
    assert post_attributes(api)[-1] == {"c": 3}


async def test_delete_with_a_non_204_status_leaves_the_cache_alone() -> None:
    api = make_api()
    cached = seed(api, make_state_dict("sensor.test", "on"))
    api.rest_request = rest_by_method(delete=MagicMock(status=HTTPStatus.OK, reason="OK"))

    with pytest.raises(RuntimeError):
        await api.delete_entity("sensor.test")

    assert api_state_proxy(api).states["sensor.test"] is cached


async def test_delete_without_a_state_proxy_succeeds() -> None:
    api = make_api()
    cast("MagicMock", api.hassette.try_state_proxy).return_value = None
    api.rest_request = rest_by_method(delete=MagicMock(status=HTTPStatus.NO_CONTENT))

    await api.delete_entity("sensor.test")


def post_attributes(api: Api) -> list[dict[str, Any]]:
    """The attributes each POST ``api.rest_request`` was awaited with, in order."""
    return [
        c.kwargs["data"]["attributes"] for c in as_async_mock(api.rest_request).await_args_list if c.args[0] == "POST"
    ]


async def test_delayed_removal_event_does_not_clear_the_mark_of_a_newer_write() -> None:
    """A delete's removal event landing after two recreating writes must not make the older recreation event current."""
    api = make_api()
    proxy = accept_state_events(api)
    old = make_state_dict("sensor.test", "on", attributes={"gone": True}, last_updated=T0)
    seed(api, old)
    ha = FakeHomeAssistant("sensor.test", old)
    api.rest_request = AsyncMock(side_effect=ha.rest_request)

    await api.delete_entity("sensor.test")
    await api.set_state("sensor.test", "on", {"a": 1})
    await api.set_state("sensor.test", "on", {"b": 2})
    (_, _), (_, first_write), _ = ha.pending
    await proxy.apply_state_change(make_full_state_change_event("sensor.test", old, None))  # the delayed removal
    await proxy.apply_state_change(make_full_state_change_event("sensor.test", None, first_write))  # 1st write's event
    await api.set_state("sensor.test", "on", {"c": 3})

    assert post_attributes(api)[-1] == {"a": 1, "b": 2, "c": 3}


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(["unexpected"], id="not-a-dict"),
        pytest.param({"entity_id": "sensor.test", "state": "on", "attributes": {}}, id="no-last-updated"),
    ],
)
async def test_unusable_reply_makes_the_next_write_read_the_entity_first(reply: Any) -> None:
    """Home Assistant applied the write but its reply can't be ordered: the next write must not merge from the cache."""
    api = make_api()
    seed(api, make_state_dict("sensor.test", "off", attributes={"a": 1}, last_updated=T0))
    applied = make_state_dict("sensor.test", "on", attributes={"a": 1, "b": 2}, last_updated=T1)
    api.rest_request = serve_writes([reply, SECOND_REPLY], get=applied)

    await api.set_state("sensor.test", "on", {"b": 2})
    await api.set_state("sensor.test", "on", {"c": 3})

    assert [c.args[0] for c in as_async_mock(api.rest_request).await_args_list] == ["POST", "GET", "POST"]
    assert post_attributes(api)[-1] == {"a": 1, "b": 2, "c": 3}


async def test_write_that_raised_after_it_may_have_applied_makes_the_next_write_read_the_entity_first() -> None:
    """A timed-out or lost POST may have applied, so a retried set_state reads Home Assistant instead of the cache."""
    api = make_api()
    cached = seed(api, make_state_dict("sensor.test", "off", attributes={"a": 1}, last_updated=T0))
    applied = make_state_dict("sensor.test", "on", attributes={"a": 1, "b": 2}, last_updated=T1)
    api.rest_request = rest_by_method(post=ResponseLostError("response lost"), get=json_response(applied))

    with pytest.raises(ResponseLostError):
        await api.set_state("sensor.test", "on", {"b": 2})
    api.rest_request = serve_writes([SECOND_REPLY], get=applied)
    await api.set_state("sensor.test", "on", {"c": 3})

    assert [c.args[0] for c in as_async_mock(api.rest_request).await_args_list] == ["GET", "POST"]
    assert post_attributes(api)[-1] == {"a": 1, "b": 2, "c": 3}
    assert cached["attributes"] == {"a": 1}


async def test_event_for_a_write_made_before_a_delete_does_not_bring_the_deleted_attributes_back() -> None:
    """The first write's event lands after the delete evicted the entity; the next write must read Home Assistant."""
    api = make_api()
    proxy = accept_state_events(api)
    first = make_state_dict("sensor.test", "on", attributes={"a": 1}, last_updated=T1)
    api.rest_request = rest_by_method(
        post=json_response(first), delete=MagicMock(status=HTTPStatus.NO_CONTENT), get=EntityNotFoundError("gone")
    )

    await api.set_state("sensor.test", "on", {"a": 1})
    await api.delete_entity("sensor.test")
    await proxy.apply_state_change(make_full_state_change_event("sensor.test", None, first))  # the delayed event
    assert proxy.get_fresh_state("sensor.test") is None

    api.rest_request = rest_by_method(post=on_reply(), get=EntityNotFoundError("gone"))
    await api.set_state("sensor.test", "on", {"c": 3})

    assert post_attributes(api) == [{"c": 3}]
