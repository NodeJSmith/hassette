"""API interface for interacting with Home Assistant's REST and WebSocket APIs.

The Api provides both async and sync methods for all Home Assistant interactions including
state management, service calls, event firing, and data retrieval. Automatically handles
authentication, retries, and type conversion for a seamless developer experience.

Fire-and-forget methods (``call_service``, ``fire_event``, ``set_state``, ``turn_on``,
``turn_off``, ``toggle``, ``notify``) return a ``Coroutine`` and must be awaited.

Examples:
    Getting entity states

    ```python
    # Get all states (typed)
    states = await self.api.get_states()

    # Get specific entity state with type hint
    light_state: states.LightState = await self.api.get_state("light.kitchen")
    brightness = light_state.attributes.brightness

    # Get raw state data
    raw_state = await self.api.get_state_raw("sensor.temperature")
    ```

    Calling services

    ```python
    # Basic service call
    await self.api.call_service("light", "turn_on", target={"entity_id": "light.kitchen"})

    # Service call with data
    await self.api.call_service(
        "light",
        "turn_on",
        target={"entity_id": "light.living_room"},
        brightness=200,
        color_name="blue"
    )

    # Using target parameter for multiple entities
    await self.api.call_service(
        "light",
        "turn_off",
        target={"entity_id": ["light.kitchen", "light.living_room"]}
    )
    ```

    Convenience methods

    ```python
    # Turn entities on/off
    await self.api.turn_on("light.kitchen", brightness=150)
    await self.api.turn_off("light.living_room")
    await self.api.toggle("switch.fan")

    # Send a notification through notify.<notifier>
    await self.api.notify("The garage door is still open", "mobile_app_phone")
    ```

    Setting states

    ```python
    # Set entity state with attributes
    await self.api.set_state("sensor.custom", "active", {"last_update": "now"})

    # Set state with updated attributes
    await self.api.set_state("sensor.custom", "active", {"battery": 85})
    ```

    Firing custom events

    ```python
    # Simple event
    await self.api.fire_event("custom_event", {"message": "Hello"})

    # Complex event data
    await self.api.fire_event(
        "automation_triggered",
        {
            "automation": "morning_routine",
            "trigger": "time",
            "timestamp": self.now().format_iso()
        }
    )
    ```

    Template rendering

    ```python
    # Render Jinja2 templates
    result = await self.api.render_template("{{ states('sensor.temperature') }}")

    # Complex template with context
    template = "{% if states('light.kitchen') == 'on' %}on{% else %}off{% endif %}"
    status = await self.api.render_template(template)
    ```

    History and logbook data

    ```python
    from datetime import datetime, timedelta

    # Get entity history
    end_time = self.now()
    start_time = end_time.subtract(hours=24)

    history = await self.api.get_history(
        entity_id="sensor.temperature",
        start_time=start_time,
        end_time=end_time
    )

    # Get logbook entries
    logbook = await self.api.get_logbook(
        start_time=start_time,
        end_time=end_time,
        entity_id="light.kitchen"
    )
    ```

    Using the sync facade

    ```python
    # For sync apps or when async is not available
    states = self.api.sync.get_states()
    self.api.sync.call_service("light", "turn_on", entity_id="light.kitchen")
    ```

    Handling missing entities

    ```python
    from hassette.exceptions import EntityNotFoundError
    from hassette import states

    try:
        state: states.LightState = await self.api.get_state("light.missing_light")
    except EntityNotFoundError:
        self.logger.warning("Entity not found")

    # or

    state: states.LightState | None = await self.api.get_state_or_none("light.missing_light")
    if state is None:
        self.logger.warning("Entity not found")
    ```

"""

import typing
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

import aiohttp
from hassette_wire import LogLevel

from hassette.api.entity_data import ApiEntityDataMixin
from hassette.api.service_calls import ApiServiceCallsMixin
from hassette.api.writes import ApiWrite, RestRequest, WireRequest, WsRequest
from hassette.exceptions import (
    CommandNotSentError,
    CommandRejectedError,
    OutcomeUnknownError,
    UnableToConvertStateError,
)
from hassette.exceptions.connection import WS_NOT_CONNECTED_MESSAGE
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready
from hassette.utils.hass_utils import context_id_of


def _expect_list(val: Any, context: str) -> list:
    """Assert that *val* is a list, raising TypeError with context if not.

    Uses TypeError instead of AssertionError so callers can catch it
    meaningfully, and so it survives ``python -O`` (which strips ``assert``).
    """
    if not isinstance(val, list):
        raise TypeError(f"Expected list from {context}, got {type(val).__name__}: {val!r}")
    return val


def _expect_dict(val: Any, context: str) -> dict:
    """Assert that *val* is a dict, raising TypeError with context if not."""
    if not isinstance(val, dict):
        raise TypeError(f"Expected dict from {context}, got {type(val).__name__}: {val!r}")
    return val


# Only imported by hassette.api.helpers (cross-module) — pyright's reportUnusedFunction does not
# credit a leading-underscore name's use in another module, so it flags this as unused without
# the suppression below.
async def _ws_helper_call(  # pyright: ignore[reportUnusedFunction]
    api: "Api", domain: str, operation: str, **data: Any
) -> Any:
    """Send a helper read (``<domain>/list``) with ``ws_send_and_wait``, naming the command if it is rejected.

    Helper writes go through ``Api.send_write`` instead. A read may be re-sent on a response timeout, as
    every read may. Only a rejection is rewrapped, by the same ``helper_rejection`` the writes use; a
    disconnect (``ResponseLostError``) or timeout (``ResponseTimeoutError``) propagates unchanged.
    """
    payload = {"type": f"{domain}/{operation}", **data}
    try:
        return await api.ws_send_and_wait(**payload)
    except CommandRejectedError as exc:
        raise helper_rejection(exc, WsRequest(payload)) from exc


# Imported here (rather than with the other top-of-file imports) because `helpers.py` imports
# `_expect_list`, `_expect_dict`, and `_ws_helper_call` from this module — importing HelperClient
# (or `helper_rejection`, which `_ws_helper_call` calls)
# any earlier would create a circular import that fails at runtime (those names would not yet be
# bound on this module when helpers.py's `from .api import ...` executes).
from hassette.api.helpers import HelperClient, helper_rejection  # noqa: E402

# Also deferred until after the helper functions above are defined: `sync.py` imports
# `sync_helpers.py`, which imports `helpers.py` (for `HelperDomain`) at runtime — the same
# transitive path as the `HelperClient` import above, so it is subject to the same ordering
# constraint.
from .sync import ApiSyncFacade  # noqa: E402

if typing.TYPE_CHECKING:
    from hassette_wire import ApiWriteKind

    from hassette import Hassette
    from hassette.core.api_resource import ApiResource
    from hassette.core.api_write_recorder import ApiWriteHandle
    from hassette.events import HassStateDict
    from hassette.models.states import BaseState


class Api(ApiServiceCallsMixin, ApiEntityDataMixin, Resource):
    """API service for interacting with Home Assistant.

    This service provides methods to interact with the Home Assistant API, including reading and writing
    entity states, calling services, and firing events.
    """

    sync: ApiSyncFacade
    """Synchronous facade for the API service."""

    helpers: HelperClient
    """Client for CRUD operations on Home Assistant helper entities."""

    _api_service: "ApiResource"
    """Internal API service instance."""

    _write_owner: tuple[str, str] | None
    """``(app_key, instance_name)`` of the app whose writes this Api records; None records nothing."""

    def __init__(self, hassette: "Hassette", *, parent: Resource | None = None) -> None:
        super().__init__(hassette, parent=parent)
        self._api_service = self.hassette.api_service
        # helpers must be constructed before sync — ApiSyncFacade.__init__ reads
        # self._api.helpers to wire its own nested HelperClientSyncFacade.
        self.helpers = self.add_child(HelperClient, api=self)
        self.sync = self.add_child(ApiSyncFacade, api=self)
        self._write_owner = None

    async def on_initialize(self) -> None:
        """Mark the API ready; transport is delegated to ``hassette.api_service``, so there is nothing to set up."""
        mark_ready(self, reason="API initialized")

    @property
    def config_log_level(self) -> LogLevel:
        """Return the log level from the config for this resource."""
        return self.hassette.config.logging.api

    def record_writes_for(self, app_key: str, instance_name: str) -> None:
        """Record this Api's named writes as the given app instance's (``api_writes``). Called by ``App``."""
        self._write_owner = (app_key, instance_name)

    # dup-ignore-start: begin_write signature restated in the mixins' host stubs
    def begin_write(
        self,
        kind: "ApiWriteKind",
        operation: str | None,
        *,
        target: dict[str, list[str]] | None = None,
        data: Any = None,
        fire_and_forget: bool = False,
    ) -> "ApiWriteHandle | None":
        # dup-ignore-end
        """Enqueue a ``pending`` record for a named write about to be sent; None when this Api records nothing.

        Call once per write, before the request is registered or sent, from the write's async body.
        ``data`` comes from the caller's own payload, so ``SecretStr`` values stay masked in the record.
        """
        if self._write_owner is None:
            return None
        app_key, instance_name = self._write_owner
        return self.hassette.api_write_recorder.begin(
            api_logger=self.logger,
            app_key=app_key,
            instance_name=instance_name,
            kind=kind,
            operation=operation,
            target=target,
            data=data,
            fire_and_forget=fire_and_forget,
        )

    async def ws_send_and_wait(
        self, *, retry_on_timeout: bool = True, record: "ApiWriteHandle | None" = None, **data: Any
    ) -> Any:
        """Send a WebSocket message and wait for a response.

        Internal transport method, unsupported for app code. Use a named ``Api`` method instead.

        Args:
            retry_on_timeout: Whether a response timeout may be retried. Defaults to True.
                Pass False for a non-idempotent command — a retry re-sends it, duplicating a side
                effect Home Assistant may already have applied. A timeout then raises
                ``ResponseTimeoutError``. See :meth:`WebsocketService.send_and_wait`.
                After retries the raised class describes the last attempt only, so a
                ``CommandNotSentError`` after an earlier timeout doesn't prove the command never
                reached Home Assistant.
            record: The write's record (``begin_write``), resolved by its reply or the connection's
                end. Requires ``retry_on_timeout=False``. The caller side records only ``not_sent``.
            **data: The data to send as a JSON payload. ``retry_on_timeout`` and ``record`` are
                consumed here, so they are the names this method cannot forward as payload fields.

        Raises:
            CommandNotSentError: If the connection isn't established or the write failed.
            CommandRejectedError: If Home Assistant answered with an error.
            OutcomeUnknownError: If no response arrived (``ResponseTimeoutError``) or the
                connection dropped while waiting (``ResponseLostError``).
        """
        on_resolve = record.resolve if record is not None else None
        try:
            if not self._api_service.ws_conn.is_connected:
                raise CommandNotSentError(WS_NOT_CONNECTED_MESSAGE)
            return await self._api_service.ws_conn.send_and_wait(
                retry_on_timeout=retry_on_timeout, on_resolve=on_resolve, **data
            )
        except (CommandRejectedError, OutcomeUnknownError):
            # Sent: the pending-reply entry owns the record and already resolved it, or will.
            raise
        except Exception:
            # Not sent. If the connection dropped mid-send, fail_all resolved the record first, and it
            # keeps that outcome.
            if record is not None:
                record.resolve("not_sent")
            raise

    async def ws_send_json(self, *, record: "ApiWriteHandle | None" = None, **data: Any) -> None:
        """Send a WebSocket message without waiting for a response.

        Internal transport method, unsupported for app code. Use a named ``Api`` method instead.

        Args:
            record: The write's record (``begin_write``). The reply is then tracked in the background
                and resolves it; without one, nothing waits for the reply.
            **data: The JSON payload. ``record`` is consumed here, so it cannot be a payload field.

        Raises:
            CommandNotSentError: If the connection isn't established or the write failed.
        """
        try:
            if not self._api_service.ws_conn.is_connected:
                raise CommandNotSentError(WS_NOT_CONNECTED_MESSAGE)
            if record is None:
                await self._api_service.ws_conn.send_json(**data)
            else:
                await self._api_service.ws_conn.send_fire_and_forget(record.resolve, **data)
        except Exception:
            if record is not None:
                record.resolve("not_sent")
            raise

    # dup-ignore-start: send_write signature restated in the write hosts' stubs
    async def send_write(
        self,
        write: ApiWrite,
        *,
        prepare: Callable[[], Awaitable[WireRequest]] | None = None,
        on_rejected: Callable[[CommandRejectedError, WsRequest], Exception] | None = None,
    ) -> Any:
        # dup-ignore-end
        """Record a named write and send it once over the transport its delivery mode names.

        Internal send step, unsupported for app code. Use a named ``Api`` method instead.

        The record is begun before anything is read or sent, and every path the caller sees resolves it: a
        WebSocket write that was sent is resolved by its pending-reply entry; one that wasn't, here or by the
        transport, as ``not_sent``; a REST write from its response or the exception its request raised.

        Args:
            write: The write's description. Its ``request`` is sent unless ``prepare`` is given.
            prepare: For a write that reads first: awaited after the record begins, it returns the request to
                send. If it fails, the write was never sent: the record resolves ``not_sent``, an
                ``OutcomeUnknownError`` is re-raised as ``CommandNotSentError`` (the read got no answer, which
                says nothing about the write), and any other exception propagates unchanged.
            on_rejected: Builds the exception raised, chained to the original, when Home Assistant rejects the
                WebSocket write. Given the rejection and the request sent. Never applied to ``prepare``'s errors.

        Returns:
            None for ``ws_no_wait``; the result for ``ws_ack`` and ``ws_response``; for ``rest``, the parsed body
            when the request asks for it, otherwise the response.

        Raises:
            CommandNotSentError: If the write was never sent.
            CommandRejectedError: If Home Assistant rejected a waited WebSocket write.
            OutcomeUnknownError: If a sent write got no answer.
        """
        record = self.begin_write(
            write.kind,
            write.operation,
            target=write.target,
            data=write.data,
            fire_and_forget=write.delivery == "ws_no_wait",
        )
        request = write.request
        if prepare is not None:
            try:
                request = await prepare()
            except OutcomeUnknownError as exc:
                # The read got no answer, which says nothing about the write: it was never sent.
                if record is not None:
                    record.resolve("not_sent")
                raise CommandNotSentError(
                    f"write not sent: the read before it got no answer ({type(exc).__name__}: {exc})"
                ) from exc
            except BaseException:
                if record is not None:
                    record.resolve("not_sent")
                raise

        expected = RestRequest if write.delivery == "rest" else WsRequest
        if not isinstance(request, expected):
            if record is not None:
                record.resolve("not_sent")
            raise TypeError(
                f"{write.kind} write: {write.delivery!r} delivery needs a {expected.__name__}, got {request!r}"
            )

        if isinstance(request, RestRequest):
            try:
                response = await self.rest_request(request.method, request.path, data=request.body)
                body = await response.json() if request.parse_json else None
            except BaseException as exc:
                if record is not None:
                    record.resolve_rest_failure(exc)
                raise
            # Any answer that isn't an HTTP error status means Home Assistant handled the request.
            if record is not None:
                record.resolve("success", context_id=context_id_of(body) if request.parse_json else None)
            return body if request.parse_json else response

        if write.delivery == "ws_no_wait":
            # A recorded call's reply is tracked in the background, so a rejection still reaches its record.
            await self.ws_send_json(record=record, **request.payload)
            return None
        try:
            # Never re-sent on a timeout: a lost response doesn't mean Home Assistant skipped the write.
            return await self.ws_send_and_wait(retry_on_timeout=False, record=record, **request.payload)
        except CommandRejectedError as exc:
            if on_rejected is None:
                raise
            raise on_rejected(exc, request) from exc

    async def rest_request(
        self,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        suppress_error_message: bool = False,
        **kwargs: Any,
    ) -> aiohttp.ClientResponse:
        """Make a REST request to the Home Assistant API.

        Internal transport method, unsupported for app code. Use a named ``Api`` method instead.

        Args:
            method: The HTTP method to use (e.g., "GET", "POST").
            url: The URL endpoint for the request.
            params: Query parameters for the request.
            data: JSON payload for the request.
            suppress_error_message: Whether to suppress error messages.
            kwargs: Additional keyword arguments to pass to the request.

        Returns:
            The response from the API.
        """
        return await self._api_service.rest_request(
            method, url, params=params, data=data, suppress_error_message=suppress_error_message, **kwargs
        )

    async def get_rest_request(
        self, url: str, params: dict[str, Any] | None = None, **kwargs: Any
    ) -> aiohttp.ClientResponse:
        """Make a GET request to the Home Assistant API.

        Internal transport method, unsupported for app code. Use a named ``Api`` method instead.

        Args:
            url: The URL endpoint for the request.
            params: Query parameters for the request.
            kwargs: Additional keyword arguments to pass to the request.

        Returns:
            The response from the API.
        """
        return await self.rest_request("GET", url, params=params, **kwargs)

    async def post_rest_request(
        self, url: str, data: dict[str, Any] | None = None, **kwargs: Any
    ) -> aiohttp.ClientResponse:
        """Make a POST request to the Home Assistant API.

        Internal transport method, unsupported for app code. Use a named ``Api`` method instead.

        Args:
            url: The URL endpoint for the request.
            data: JSON payload for the request.
            kwargs: Additional keyword arguments to pass to the request.

        Returns:
            The response from the API.
        """
        return await self.rest_request("POST", url, data=data, **kwargs)

    async def delete_rest_request(self, url: str, **kwargs: Any) -> aiohttp.ClientResponse:
        """Make a DELETE request to the Home Assistant API.

        Internal transport method, unsupported for app code. Use a named ``Api`` method instead.

        Args:
            url: The URL endpoint for the request.
            kwargs: Additional keyword arguments to pass to the request.

        Returns:
            The response from the API.
        """
        return await self.rest_request("DELETE", url, **kwargs)

    async def get_states_raw(self) -> list["HassStateDict"]:
        """Get all entities in Home Assistant as raw dictionaries.

        Returns:
            A list of states as dictionaries.
        """
        val = await self.ws_send_and_wait(type="get_states")
        return _expect_list(val, "get_states")

    async def get_states(self) -> list["BaseState"]:
        """Get all entities in Home Assistant, converted to their appropriate state types.

        A state that fails its domain conversion falls back to BaseState with a warning logged; one that
        fails even the BaseState conversion is skipped with an error logged. If there is no registered
        state class for a domain, the generic BaseState is used.

        Returns:
            A list of states, converted to their appropriate state types.
        """
        val = await self.get_states_raw()

        self.logger.debug("Converting states to specific state types")
        converted: list[BaseState] = []

        for raw_state in val:
            # the conversion method will handle logging any conversion errors
            with suppress(UnableToConvertStateError):
                state = self.hassette.state_registry.try_convert_state(raw_state)
                converted.append(state)

        return converted

    async def get_config(self) -> dict[str, Any]:
        """Get the Home Assistant configuration.

        Returns:
            The configuration data.
        """
        val = await self.ws_send_and_wait(type="get_config")
        return _expect_dict(val, "get_config")

    async def get_services(self) -> dict[str, Any]:
        """Get the available services in Home Assistant.

        Returns:
            The services data.
        """
        val = await self.ws_send_and_wait(type="get_services")
        return _expect_dict(val, "get_services")

    async def get_panels(self) -> dict[str, Any]:
        """Get the available panels in Home Assistant.

        Returns:
            The panels data.
        """
        val = await self.ws_send_and_wait(type="get_panels")
        return _expect_dict(val, "get_panels")
