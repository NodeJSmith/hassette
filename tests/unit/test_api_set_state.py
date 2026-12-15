"""Unit tests for where Api.set_state gets the current attributes it merges under the caller's.

A FRESH cache hit merges from the state cache and sends one POST. A miss, a cache that isn't FRESH, or no
state proxy at all reads the entity once with a suppressed GET; a 404 there means no current attributes, and
the POST creates the entity. Every successful POST hands Home Assistant's reply to the proxy's write-back.
"""

from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock, call

import pytest

from hassette.core.state_proxy import StateProxy
from hassette.core.state_proxy_sync import StateCacheFreshness
from hassette.exceptions import EntityNotFoundError
from hassette.testing import make_state_dict
from tests.support.mock_hassette import make_mock_hassette
from tests.unit.conftest import as_async_mock, make_api, rest_by_method, stub_state_proxy

if TYPE_CHECKING:
    from hassette.events import HassStateDict


def json_response(body: dict[str, Any]) -> AsyncMock:
    response = AsyncMock()
    response.json = AsyncMock(return_value=body)
    return response


async def test_fresh_cache_hit_merges_from_the_cache_with_one_post() -> None:
    api = make_api()
    proxy = stub_state_proxy(api)
    cached = make_state_dict("sensor.test", "off", attributes={"a": 1, "b": 2})
    proxy.states["sensor.test"] = cached
    reply = make_state_dict("sensor.test", "on", attributes={"a": 9, "b": 2})
    api.rest_request = rest_by_method(post=json_response(reply))

    result = await api.set_state("sensor.test", "on", {"a": 9})

    assert as_async_mock(api.rest_request).await_args_list == [
        call("POST", "states/sensor.test", data={"state": "on", "attributes": {"a": 9, "b": 2}}),
    ]
    assert result == reply
    assert cached["attributes"] == {"a": 1, "b": 2}, "the merge must not mutate the cache's dict"
    proxy.store_write_reply.assert_awaited_once_with("sensor.test", reply)


async def test_cache_miss_posts_only_caller_attributes_after_a_404() -> None:
    """A miss reads the entity; a 404 doesn't escape, and the POST carries only the caller's attributes."""
    api = make_api()
    api.rest_request = rest_by_method(
        get=EntityNotFoundError("gone"), post=json_response(make_state_dict("sensor.test", "on"))
    )

    await api.set_state("sensor.test", "on", {"a": 1})

    assert as_async_mock(api.rest_request).await_args_list == [
        call("GET", "states/sensor.test", suppress_error_message=True),
        call("POST", "states/sensor.test", data={"state": "on", "attributes": {"a": 1}}),
    ]


async def test_cache_miss_merges_with_the_entity_read_once() -> None:
    """A cache miss merges with the attributes the read returns."""
    api = make_api()
    get_resp = json_response(make_state_dict("sensor.test", "off", attributes={"a": 1, "b": 2}))
    api.rest_request = rest_by_method(get=get_resp, post=json_response(make_state_dict("sensor.test", "on")))

    await api.set_state("sensor.test", "on", {"a": 9})

    assert as_async_mock(api.rest_request).await_args_list == [
        call("GET", "states/sensor.test", suppress_error_message=True),
        call("POST", "states/sensor.test", data={"state": "on", "attributes": {"a": 9, "b": 2}}),
    ]


@pytest.mark.parametrize("freshness", [StateCacheFreshness.STALE, StateCacheFreshness.UNAVAILABLE])
async def test_cache_that_is_not_fresh_is_not_merged_from(freshness: StateCacheFreshness) -> None:
    """A stale cached entry is ignored: the GET's attributes are merged, not the cache's."""
    api = make_api()
    proxy = stub_state_proxy(api)
    proxy.cache_freshness = freshness
    proxy.states["sensor.test"] = make_state_dict("sensor.test", "off", attributes={"old": True})
    get_resp = json_response(make_state_dict("sensor.test", "off", attributes={"new": True}))
    api.rest_request = rest_by_method(get=get_resp, post=json_response(make_state_dict("sensor.test", "on")))

    await api.set_state("sensor.test", "on", {"a": 1})

    assert as_async_mock(api.rest_request).await_args_list == [
        call("GET", "states/sensor.test", suppress_error_message=True),
        call("POST", "states/sensor.test", data={"state": "on", "attributes": {"new": True, "a": 1}}),
    ]


async def test_reply_from_the_get_path_is_written_back() -> None:
    api = make_api()
    reply = make_state_dict("sensor.test", "on", attributes={"a": 1})
    api.rest_request = rest_by_method(get=EntityNotFoundError("gone"), post=json_response(reply))

    await api.set_state("sensor.test", "on", {"a": 1})

    stub_state_proxy(api).store_write_reply.assert_awaited_once_with("sensor.test", reply)


async def test_failed_post_writes_nothing_back() -> None:
    api = make_api()
    proxy = stub_state_proxy(api)
    proxy.states["sensor.test"] = make_state_dict("sensor.test", "off")
    api.rest_request = rest_by_method(post=RuntimeError("boom"))

    with pytest.raises(RuntimeError, match="boom"):
        await api.set_state("sensor.test", "on")

    proxy.store_write_reply.assert_not_awaited()


async def test_without_a_state_proxy_the_entity_is_read_and_nothing_is_written_back() -> None:
    api = make_api()
    cast("MagicMock", api.hassette.try_state_proxy).return_value = None
    api.rest_request = rest_by_method(
        get=EntityNotFoundError("gone"), post=json_response(make_state_dict("sensor.test", "on"))
    )

    await api.set_state("sensor.test", "on", {"a": 1})

    assert [c.args[0] for c in as_async_mock(api.rest_request).await_args_list] == ["GET", "POST"]


def fresh_state_proxy(api_hassette: Any) -> StateProxy:
    """A real StateProxy with a FRESH, empty cache, wired as ``api_hassette``'s state proxy."""
    proxy = StateProxy(make_mock_hassette(sealed=False), parent=None)
    proxy._cache_freshness = StateCacheFreshness.FRESH
    cast("MagicMock", api_hassette.try_state_proxy).return_value = proxy
    return proxy


async def test_back_to_back_writes_keep_attributes_before_the_echo() -> None:
    """The second write merges over the first one's stored reply, with no state_changed event applied between."""
    api = make_api()
    proxy = fresh_state_proxy(api.hassette)
    proxy.states["sensor.test"] = cast(
        "HassStateDict", make_state_dict("sensor.test", "off", attributes={}, last_updated="2024-01-01T00:00:00+00:00")
    )
    replies = iter(
        [
            make_state_dict("sensor.test", "on", attributes={"a": 1, "b": 2}, last_updated="2024-01-01T00:00:01+00:00"),
            make_state_dict("sensor.test", "on", attributes={"a": 9, "b": 2}, last_updated="2024-01-01T00:00:02+00:00"),
        ]
    )

    async def respond(method: str, *_args: Any, **_kwargs: Any) -> AsyncMock:
        assert method == "POST", "a fresh cache hit must not read the entity"
        return json_response(next(replies))

    api.rest_request = AsyncMock(side_effect=respond)

    await api.set_state("sensor.test", "on", {"a": 1, "b": 2})
    await api.set_state("sensor.test", "on", {"a": 9})

    second_post = as_async_mock(api.rest_request).await_args_list[1]
    assert second_post.kwargs["data"]["attributes"] == {"a": 9, "b": 2}


async def test_delete_then_set_state_does_not_merge_the_deleted_attributes() -> None:
    api = make_api()
    proxy = fresh_state_proxy(api.hassette)
    proxy.states["sensor.test"] = cast(
        "HassStateDict", make_state_dict("sensor.test", "on", attributes={"stale": True})
    )
    api.rest_request = rest_by_method(
        delete=MagicMock(status=204),
        get=EntityNotFoundError("gone"),
        post=json_response(make_state_dict("sensor.test", "on", attributes={"a": 1})),
    )

    await api.delete_entity("sensor.test")
    await api.set_state("sensor.test", "on", {"a": 1})

    assert as_async_mock(api.rest_request).await_args_list == [
        call("DELETE", "states/sensor.test", data=None),
        call("GET", "states/sensor.test", suppress_error_message=True),
        call("POST", "states/sensor.test", data={"state": "on", "attributes": {"a": 1}}),
    ]


async def test_delete_with_a_non_204_status_leaves_the_cache_alone() -> None:
    api = make_api()
    api.rest_request = rest_by_method(delete=MagicMock(status=200, reason="OK"))

    with pytest.raises(RuntimeError):
        await api.delete_entity("sensor.test")

    stub_state_proxy(api).evict_deleted_entity.assert_not_awaited()


async def test_delete_without_a_state_proxy_succeeds() -> None:
    api = make_api()
    cast("MagicMock", api.hassette.try_state_proxy).return_value = None
    api.rest_request = rest_by_method(delete=MagicMock(status=204))

    await api.delete_entity("sensor.test")
