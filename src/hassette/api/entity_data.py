"""Entity state, history, and REST data methods of :class:`~hassette.api.api.Api`."""

import typing
from enum import StrEnum
from http import HTTPStatus
from typing import Any

from whenever import Date, PlainDateTime, ZonedDateTime

from hassette.api.writes import ApiWrite, RestRequest
from hassette.const.misc import FalseySentinel
from hassette.event_handling.accessors import get_path
from hassette.exceptions import EntityNotFoundError
from hassette.models.entities import BaseEntity
from hassette.models.history import HistoryEntry, normalize_history
from hassette.utils.request_utils import format_time_param

if typing.TYPE_CHECKING:
    import logging
    from collections.abc import Awaitable, Callable

    import aiohttp

    from hassette import Api, Hassette
    from hassette.api.writes import WireRequest, WsRequest
    from hassette.events import HassStateDict
    from hassette.exceptions import CommandRejectedError
    from hassette.models.entities import EntityT
    from hassette.models.states import BaseState
    from hassette.resources.base import Resource


class ApiEntityDataMixin:
    """Entity state, history, logbook, calendar, and template methods on :class:`~hassette.api.api.Api`."""

    # Provided by Resource / Api; declared here for type narrowing within the mixin.
    hassette: "Hassette"
    parent: "Resource | None"
    logger: "logging.Logger"

    if typing.TYPE_CHECKING:

        async def rest_request(
            self,
            method: str,
            url: str,
            params: dict[str, Any] | None = None,
            data: dict[str, Any] | None = None,
            suppress_error_message: bool = False,
            **kwargs: Any,
        ) -> aiohttp.ClientResponse:
            """Type-checking stub for :meth:`Api.rest_request`, which sends a REST request to Home Assistant."""
            ...

        async def get_rest_request(
            self, url: str, params: dict[str, Any] | None = None, **kwargs: Any
        ) -> aiohttp.ClientResponse:
            """Type-checking stub for :meth:`Api.get_rest_request`, which sends a GET request."""
            ...

        async def post_rest_request(
            self, url: str, data: dict[str, Any] | None = None, **kwargs: Any
        ) -> aiohttp.ClientResponse:
            """Type-checking stub for :meth:`Api.post_rest_request`, which sends a POST request."""
            ...

        async def send_write(
            self,
            write: ApiWrite,
            *,
            prepare: "Callable[[], Awaitable[WireRequest]] | None" = None,
            on_rejected: "Callable[[CommandRejectedError, WsRequest], Exception] | None" = None,
        ) -> Any:
            """Type-checking stub for :meth:`Api.send_write`, which records a named write and sends it."""
            ...

    async def get_state_raw(self, entity_id: str) -> "HassStateDict":
        """Get the state of a specific entity.

        Args:
            entity_id: The ID of the entity to get the state for.

        Returns:
            The state of the entity as raw data.
        """
        url = state_path(entity_id)
        response = await self.get_rest_request(url)
        return await response.json()

    async def entity_exists(self, entity_id: str) -> bool:
        """Check if a specific entity exists.

        Args:
            entity_id: The ID of the entity to check.

        Returns:
            True if the entity exists, False otherwise.
        """
        try:
            url = state_path(entity_id)
            response = await self.rest_request("GET", url, suppress_error_message=True)
            await response.json()
            return True
        except EntityNotFoundError:
            return False

    async def get_entity(self, entity_id: str, model: type["EntityT"]) -> "EntityT":
        """Get an entity object for a specific entity.

        Args:
            entity_id: The ID of the entity to get.
            model: The model class to use for the entity.

        Returns:
            The entity object.
        """
        if not issubclass(model, BaseEntity):
            raise TypeError(f"Model {model!r} is not a valid BaseEntity subclass")

        raw = await self.get_state_raw(entity_id)

        entity = model.model_validate({"state": raw})
        # The entity's actions go through this Api, so an app's entity writes are recorded as that app's.
        entity._api = typing.cast("Api", self)  # pyright: ignore[reportPrivateUsage]
        return entity

    async def get_entity_or_none(self, entity_id: str, model: type["EntityT"]) -> "EntityT | None":
        """Get an entity object for a specific entity, or None if it does not exist.

        Args:
            entity_id: The ID of the entity to get.
            model: The model class to use for the entity.

        Returns:
            The entity object, or None if it does not exist.
        """
        try:
            return await self.get_entity(entity_id, model)
        except EntityNotFoundError:
            return None

    async def get_state(self, entity_id: str) -> "BaseState":
        """Get the state of a specific entity.

        Args:
            entity_id: The ID of the entity to get the state for.

        Returns:
            The state of the entity converted to the specified model type.
        """
        raw = await self.get_state_raw(entity_id)
        return self.hassette.state_registry.try_convert_state(raw, entity_id)

    async def get_state_or_none(self, entity_id: str) -> "BaseState | None":
        """Get the state of a specific entity, or None if it does not exist.

        Args:
            entity_id: The ID of the entity to get the state for.

        Returns:
            The state of the entity converted to the specified model type, or None if it does not exist.
        """
        try:
            return await self.get_state(entity_id)
        except EntityNotFoundError:
            return None

    async def get_state_value(self, entity_id: str) -> Any:
        """Get the state of a specific entity without converting it to a state object.

        Args:
            entity_id: The ID of the entity to get the state for.

        Returns:
            The state of the entity as raw data.

        Note:
            While most default methods in this library work with state objects for
            strong typing, this method is designed to return the raw state value,
            as it is likely overkill to convert it to a state object for simple state value retrieval.
        """
        raw_state = await self.get_state_raw(entity_id)
        return raw_state.get("state")

    async def get_attribute(self, entity_id: str, attribute: str) -> Any | FalseySentinel:
        """Get a specific attribute of an entity.

        Args:
            entity_id: The ID of the entity to get the attribute for.
            attribute: The name of the attribute to retrieve. Can be a dot-separated path for nested attributes.

        Returns:
            The value of the specified attribute. An attribute the typed attributes model declares but HA
            omits returns the model default (usually None); an undeclared absent attribute or a failed path
            step returns the MISSING_VALUE sentinel.
        """
        entity = await self.get_state(entity_id)
        return get_path(attribute)(entity.attributes)

    async def get_history(
        self,
        entity_id: str,
        start_time: PlainDateTime | ZonedDateTime | Date | str,
        end_time: PlainDateTime | ZonedDateTime | Date | str | None = None,
        significant_changes_only: bool = True,
        minimal_response: bool = False,
        no_attributes: bool = False,
    ) -> list[HistoryEntry]:
        """Get the history of a specific entity.

        Args:
            entity_id: The ID of the entity to get the history for.
            start_time: The start time for the history range.
            end_time: The end time for the history range. When omitted, Home Assistant ends the range
                one day after `start_time`, not at the current time.
            significant_changes_only: Whether to leave out entries where only attributes changed. Home Assistant
                keeps them for a few domains, such as `climate`, even when True. For most domains,
                `minimal_response` leaves them out even when this is False.
            minimal_response: Whether to request a minimal response.
            no_attributes: Whether to exclude attributes from the response.

        Returns:
            A list of history entries for the specified entity.
        """
        if "," in entity_id:
            raise ValueError("Entity ID should not contain commas. Use `get_histories` for multiple entities.")

        entries = await fetch_history(
            self,
            entity_id=entity_id,
            start_time=start_time,
            end_time=end_time,
            significant_changes_only=significant_changes_only,
            minimal_response=minimal_response,
            no_attributes=no_attributes,
        )

        if not entries:
            return []

        if len(entries) != 1:
            raise RuntimeError(f"Expected a single list of history entries from HA, got {len(entries)}")

        return [HistoryEntry.model_validate(entry) for entry in entries[0]]

    async def get_histories(
        self,
        entity_ids: list[str],
        start_time: PlainDateTime | ZonedDateTime | Date | str,
        end_time: PlainDateTime | ZonedDateTime | Date | str | None = None,
        significant_changes_only: bool = True,
        minimal_response: bool = False,
        no_attributes: bool = False,
    ) -> dict[str, list[HistoryEntry]]:
        """Get the history for multiple entities.

        Args:
            entity_ids: The IDs of the entities to get the history for.
            start_time: The start time for the history range.
            end_time: The end time for the history range. When omitted, Home Assistant ends the range
                one day after `start_time`, not at the current time.
            significant_changes_only: Whether to leave out entries where only attributes changed. Home Assistant
                keeps them for a few domains, such as `climate`, even when True. For most domains,
                `minimal_response` leaves them out even when this is False.
            minimal_response: Whether to request a minimal response.
            no_attributes: Whether to exclude attributes from the response.

        Returns:
            A dictionary mapping entity IDs to their respective history entries.
        """
        entity_id = ",".join(entity_ids)

        entries = await fetch_history(
            self,
            entity_id=entity_id,
            start_time=start_time,
            end_time=end_time,
            significant_changes_only=significant_changes_only,
            minimal_response=minimal_response,
            no_attributes=no_attributes,
        )

        if not entries:
            return {}

        return {
            history_list[0]["entity_id"]: [HistoryEntry.model_validate(entry) for entry in history_list]
            for history_list in entries
        }

    async def get_logbook(
        self,
        entity_id: str,
        start_time: PlainDateTime | ZonedDateTime | Date | str,
        end_time: PlainDateTime | ZonedDateTime | Date | str,
    ) -> list[dict[str, Any]]:
        """Get the logbook entries for a specific entity.

        Args:
            entity_id: The ID of the entity to get the logbook entries for.
            start_time: The start time for the logbook range.
            end_time: The end time for the logbook range.

        Returns:
            A list of logbook entries for the specified entity.
        """
        url = f"logbook/{format_time_param(start_time)}"
        params = {"entity": entity_id, "end_time": end_time}

        response = await self.get_rest_request(url, params=params)

        return await response.json()

    async def set_state(
        self,
        entity_id: str | StrEnum,
        state: Any,
        attributes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Set the state of a specific entity.

        Home Assistant replaces the whole attribute set on a write, so the current attributes are merged in first.
        They come from the state cache when it is fresh and holds the entity, and from a read of the entity
        otherwise. The cache lags changes made elsewhere until their ``state_changed`` event arrives, so a merge in
        that window overwrites them. A write made before the previous write's ``state_changed`` event has arrived
        reads the entity from Home Assistant first, and the reply is not stored in the cache: ``self.states`` shows
        a write only once its event lands.

        Args:
            entity_id: The ID of the entity to set the state for.
            state: The new state value to set.
            attributes: Attributes to overlay on the entity's current attributes. Keys not named are kept.

        Returns:
            The response from Home Assistant after setting the state.

        Raises:
            CommandNotSentError: If the write was never sent, including when the entity had to be read first and
                that read got no answer (that read's error is the ``__cause__``).
        """
        entity_id = str(entity_id)
        attributes = attributes or {}

        def post_with(current_attributes: dict[str, Any]) -> RestRequest:
            # This client-side merge is load-bearing: HA's POST /api/states/{id} replaces the attribute set
            # rather than merging it, so a partial write would wipe the attributes it doesn't name.
            # See tests/system/test_api.py::test_set_state_preserves_unnamed_attributes.
            body = {"state": state, "attributes": current_attributes | attributes}
            return RestRequest("POST", state_path(entity_id), body=body, parse_json=True)

        async def read_then_post() -> RestRequest:
            # One suppressed GET: a missing entity (or one removed mid-call) means no current attributes,
            # and the POST creates it. If the GET fails, the POST never runs (send_write records not_sent).
            try:
                response = await self.rest_request("GET", state_path(entity_id), suppress_error_message=True)
                return post_with((await response.json()).get("attributes") or {})
            except EntityNotFoundError:
                return post_with({})

        proxy = self.hassette.state_proxy
        freshness = proxy.cache_freshness
        cached = proxy.get_fresh_state(entity_id)
        # The write records what the caller asked for; the request sends the merged attributes.
        write = ApiWrite(
            kind="set_state",
            operation=None,
            target={"entity_id": [entity_id]},
            data={"state": state, "attributes": attributes},
            request=post_with(cached.get("attributes") or {}) if cached is not None else None,
        )
        # Only a fresh cache hit can skip the read: a miss may be an entity created elsewhere whose event hasn't
        # arrived, and a stale cache may lack attributes that changed while the connection was down.
        # Mark the entity before sending, after the lookup above: a write that raises with an unknown outcome may
        # still have applied, and the next set_state must not merge from a cache that hasn't seen it.
        sent = proxy.note_write_sent(entity_id)
        reply = await self.send_write(write, prepare=None if cached is not None else read_then_post)

        proxy.note_own_write(entity_id, reply, sent)
        self.logger.debug(
            "set_state wrote %s",
            entity_id,
            extra={
                "entity_id": entity_id,
                "cache_hit": cached is not None,
                "cache_freshness": freshness,
            },
        )
        return reply

    async def get_camera_image(
        self,
        entity_id: str,
        timestamp: PlainDateTime | ZonedDateTime | Date | str | None = None,
    ) -> bytes:
        """Get the latest camera image for a specific entity.

        Args:
            entity_id: The ID of the camera entity to get the image for.
            timestamp: Forwarded to Home Assistant's ``camera_proxy`` endpoint, which ignores it; the
                latest image is always returned.

        Returns:
            The camera image data.
        """
        url = f"camera_proxy/{entity_id}"
        params = {"timestamp": timestamp} if timestamp else {}

        response = await self.get_rest_request(url, params=params)

        return await response.read()

    async def get_calendars(self) -> list[dict[str, Any]]:
        """Get the list of calendars."""
        url = "calendars"
        response = await self.get_rest_request(url)
        return await response.json()

    async def get_calendar_events(
        self,
        calendar_id: str,
        start_time: PlainDateTime | ZonedDateTime | Date | str,
        end_time: PlainDateTime | ZonedDateTime | Date | str,
    ) -> list[dict[str, Any]]:
        """Get events from a specific calendar.

        Args:
            calendar_id: The ID of the calendar to get events from.
            start_time: The start time for the event range.
            end_time: The end time for the event range.

        Returns:
            A list of calendar events.
        """
        url = f"calendars/{calendar_id}/events"
        params = {"start": start_time, "end": end_time}

        response = await self.get_rest_request(url, params=params)
        return await response.json()

    async def render_template(
        self,
        template: str,
        variables: dict[str, Any] | None = None,
    ) -> str:
        """Render a template with given variables.

        Args:
            template: The template string to render.
            variables: Variables to use in the template.

        Returns:
            The rendered template result.
        """
        url = "template"
        data = {"template": template, "variables": variables or {}}

        response = await self.post_rest_request(url, data=data)
        return await response.text()

    async def delete_entity(self, entity_id: str) -> None:
        """Delete a specific entity.

        Args:
            entity_id: The ID of the entity to delete.

        Raises:
            EntityNotFoundError: If the entity does not exist.
            HttpRequestError: If Home Assistant answers with any other HTTP error status.
            RuntimeError: If Home Assistant answers with a success status other than 204.
            CommandNotSentError: If the request never reached Home Assistant (retried first).
            OutcomeUnknownError: If the request timed out (``ResponseTimeoutError``) or its connection
                dropped (``ResponseLostError``) after it was sent; not retried, since it may have applied.
        """
        # A delete is a write like set_state: mark the entity first, so an event for an earlier write that lands
        # after the eviction below can't put the deleted entity's attributes back in front of a later set_state.
        proxy = self.hassette.state_proxy
        proxy.note_write_sent(entity_id)
        response = await self.send_write(
            ApiWrite(
                kind="delete_entity",
                operation=None,
                target={"entity_id": [entity_id]},
                request=RestRequest("DELETE", state_path(entity_id)),
            )
        )
        # Recorded as a success already: Home Assistant answered without an HTTP error status.
        if response.status != HTTPStatus.NO_CONTENT:
            raise RuntimeError(f"Failed to delete entity {entity_id}: {response.status} - {response.reason}")
        # Drop it from the state cache now, so a set_state that recreates it doesn't merge the deleted attributes.
        await proxy.evict_deleted_entity(entity_id)


async def fetch_history(
    api: ApiEntityDataMixin,
    *,
    entity_id: str,
    start_time: PlainDateTime | ZonedDateTime | Date | str,
    end_time: PlainDateTime | ZonedDateTime | Date | str | None,
    significant_changes_only: bool,
    minimal_response: bool,
    no_attributes: bool,
) -> list[list[dict[str, Any]]]:
    """Read history from Home Assistant, as one list of complete entry dicts per entity.

    ``entity_id`` is one ID, or several joined with commas. ``normalize_history`` fills in what a minimal
    response leaves out.
    """
    params: dict[str, Any] = {"filter_entity_id": entity_id, "end_time": end_time}
    # Home Assistant has significant_changes_only on unless the value is exactly "0". A bool would be sent as
    # "false" (see clean_kwargs), which leaves it on.
    if not significant_changes_only:
        params["significant_changes_only"] = 0
    # Sent only when set: Home Assistant turns these on whatever value they carry.
    flags = {"minimal_response": minimal_response, "no_attributes": no_attributes}
    params.update({name: value for name, value in flags.items() if value})

    response = await api.get_rest_request(f"history/period/{format_time_param(start_time)}", params=params)
    return normalize_history(await response.json())


def state_path(entity_id: str) -> str:
    """Return the REST path for a single entity's state, relative to the API root."""
    return f"states/{entity_id}"
