from typing import Any
from unittest.mock import patch

import aiohttp
import pytest

from hassette import STATE_REGISTRY
from hassette.api import Api
from hassette.core import api_resource as api_resource_module
from hassette.exceptions import EntityNotFoundError, HassetteError, HttpRequestError, ResponseTimeoutError
from hassette.models.entities.light import LightEntity
from hassette.testing._server import SimpleTestServer
from hassette.utils.request_utils import clean_kwargs


async def test_api_rest_request_sets_body_and_headers(hassette_with_mock_api: tuple[Api, SimpleTestServer]):
    """POST requests include JSON body and expected headers."""
    api_client, mock_server = hassette_with_mock_api

    mock_server.expect("POST", "/api/thing", "", json={"a": 1}, status=200)

    response = await api_client.rest_request("POST", "/api/thing", data={"a": 1})
    payload = await response.json()

    assert "application/json" in response.headers.get("Content-Type", ""), "Expected JSON response"
    assert payload == {"a": 1}, f"Expected echoed JSON, got {payload}"


async def test_api_rest_request_cleans_params(hassette_with_mock_api: tuple[Api, SimpleTestServer]):
    """Query parameters are cleaned before sending a GET request."""
    api_client, mock_server = hassette_with_mock_api

    request_params = {"keep": "x", "none": None, "empty": "  ", "flag": False}

    mock_server.expect("GET", "/api/thing", "keep=x&flag=false", status=200)

    response = await api_client.rest_request("GET", "/api/thing", params=request_params)

    assert response.status == 200, f"Expected 200 OK, got {response.status}"

    assert dict(response.request_info.url.query) == {"keep": "x", "flag": "false"}, (
        f"Unexpected query params: {response.request_info.url.query}"
    )


def test_clean_kwargs_basic():
    """clean_kwargs drops empty values and normalises booleans."""
    cleaned_kwargs = clean_kwargs(a=None, b=False, c="  ", d="x", e=5)
    assert cleaned_kwargs == {"b": "false", "d": "x", "e": 5}, f"Unexpected cleaned kwargs: {cleaned_kwargs}"


def test_clean_kwargs_drops_nested_blank_strings():
    """clean_kwargs drops blank strings inside mappings and lists, the same as at the top level."""
    cleaned_kwargs = clean_kwargs(a={"k": " ", "keep": "x", "n": None}, ids=["light.a", " ", None])
    assert cleaned_kwargs == {"a": {"keep": "x"}, "ids": ["light.a"]}, f"Unexpected cleaned kwargs: {cleaned_kwargs}"


async def test_get_state_return_type(
    hassette_with_mock_api: tuple[Api, SimpleTestServer], hass_state_dicts: list[dict[str, Any]]
):
    """get_state returns the correct type."""
    api_client, mock_server = hassette_with_mock_api

    for state_dict in hass_state_dicts:
        entity_id = state_dict["entity_id"]
        mock_server.expect("GET", f"/api/states/{entity_id}", "", json=state_dict, status=200)

        state = await api_client.get_state(entity_id)

        assert state is not None, f"Expected state for {entity_id}, got None"
        assert state.entity_id == entity_id, f"Expected entity_id {entity_id}, got {state.entity_id}"

        # Check specific types
        domain = entity_id.split(".")[0]
        expected_class = STATE_REGISTRY.resolve(domain=domain)
        assert expected_class is not None, f"No state class registered for domain {domain!r}"
        assert isinstance(state, expected_class), f"Expected {expected_class}, got {type(state)}"


async def test_get_state_or_none_returns_none_for_missing_entity(
    hassette_with_mock_api: tuple[Api, SimpleTestServer],
):
    """get_state_or_none returns None when the entity does not exist.

    Regression test: the REST layer converts 404 responses to EntityNotFoundError,
    but get_state_or_none caught aiohttp.ClientResponseError, so the error escaped
    instead of returning None as documented.
    """
    api_client, mock_server = hassette_with_mock_api

    mock_server.expect("GET", "/api/states/light.nonexistent", "", json={"message": "not found"}, status=404)

    result = await api_client.get_state_or_none("light.nonexistent")

    assert result is None, f"Expected None for missing entity, got {result!r}"


async def test_rest_request_uses_configured_timeout(hassette_with_mock_api: tuple[Api, SimpleTestServer]):
    """rest_request passes a ClientTimeout sourced from config when the caller doesn't override it."""
    api_client, mock_server = hassette_with_mock_api

    mock_server.expect("GET", "/api/thing", "", status=200)

    session = api_client.hassette.api_service._session
    assert session is not None

    original = api_client.hassette.config.rest_request_timeout_seconds
    api_client.hassette.config.rest_request_timeout_seconds = 7.25
    try:
        with patch.object(session, "request", wraps=session.request) as spy:
            await api_client.rest_request("GET", "/api/thing")
    finally:
        api_client.hassette.config.rest_request_timeout_seconds = original

    timeout = spy.call_args.kwargs["timeout"]
    assert isinstance(timeout, aiohttp.ClientTimeout)
    assert timeout.total == 7.25


async def test_rest_request_per_call_timeout_overrides_config(hassette_with_mock_api: tuple[Api, SimpleTestServer]):
    """A caller-supplied timeout kwarg is passed through untouched instead of the config default."""
    api_client, mock_server = hassette_with_mock_api

    mock_server.expect("GET", "/api/thing", "", status=200)

    session = api_client.hassette.api_service._session
    assert session is not None
    override = aiohttp.ClientTimeout(total=1.5)

    with patch.object(session, "request", wraps=session.request) as spy:
        await api_client.rest_request("GET", "/api/thing", timeout=override)

    assert spy.call_args.kwargs["timeout"] is override


async def test_rest_request_propagates_timeout_error(
    hassette_with_mock_api: tuple[Api, SimpleTestServer], monkeypatch: pytest.MonkeyPatch
):
    """A request that times out at the aiohttp boundary surfaces as ResponseTimeoutError, not a silent hang."""
    api_client, _ = hassette_with_mock_api

    session = api_client.hassette.api_service._session
    assert session is not None
    # Avoid exercising the real retry/backoff schedule in a fast unit-level check.
    monkeypatch.setattr(api_resource_module, "MAX_RETRY_ATTEMPTS", 1)

    with (
        patch.object(session, "request", side_effect=aiohttp.ServerTimeoutError("boom")),
        pytest.raises(ResponseTimeoutError) as exc_info,
    ):
        await api_client.rest_request("GET", "/api/thing")

    assert isinstance(exc_info.value.__cause__, aiohttp.ServerTimeoutError)


async def test_rest_request_wraps_non_404_status_in_http_request_error(
    hassette_with_mock_api: tuple[Api, SimpleTestServer], monkeypatch: pytest.MonkeyPatch
):
    """A non-404 HTTP failure surfaces as HttpRequestError (a HassetteError) carrying the status and reason."""
    api_client, mock_server = hassette_with_mock_api
    monkeypatch.setattr(api_resource_module, "MAX_RETRY_ATTEMPTS", 1)

    mock_server.expect("GET", "/api/thing", "", json={"message": "restarting"}, status=503)

    with pytest.raises(HttpRequestError) as exc_info:
        await api_client.rest_request("GET", "/api/thing")

    err = exc_info.value
    assert isinstance(err, HassetteError)
    assert err.status == 503
    assert err.message == "Service Unavailable"
    assert err.method == "GET"
    assert err.url == "/api/thing"
    assert isinstance(err.__cause__, aiohttp.ClientResponseError)


async def test_rest_request_404_still_raises_entity_not_found(
    hassette_with_mock_api: tuple[Api, SimpleTestServer], monkeypatch: pytest.MonkeyPatch
):
    """A 404 keeps raising EntityNotFoundError rather than the generic HttpRequestError."""
    api_client, mock_server = hassette_with_mock_api
    monkeypatch.setattr(api_resource_module, "MAX_RETRY_ATTEMPTS", 1)

    mock_server.expect("GET", "/api/thing", "", json={"message": "not found"}, status=404)

    with pytest.raises(EntityNotFoundError):
        await api_client.rest_request("GET", "/api/thing", suppress_error_message=True)


async def test_get_entity_or_none_returns_none_for_missing_entity(
    hassette_with_mock_api: tuple[Api, SimpleTestServer],
):
    """get_entity_or_none returns None when the entity does not exist (same root cause as above)."""
    api_client, mock_server = hassette_with_mock_api

    mock_server.expect("GET", "/api/states/light.nonexistent", "", json={"message": "not found"}, status=404)

    result = await api_client.get_entity_or_none("light.nonexistent", LightEntity)

    assert result is None, f"Expected None for missing entity, got {result!r}"
