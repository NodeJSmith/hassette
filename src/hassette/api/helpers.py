"""Helper CRUD client for Home Assistant input_* / counter / timer entities.

`HelperClient` exposes generic CRUD methods (`list`, `create`, `update`, `delete`) over every
`HelperDomain`, plus counter shortcuts (`increment`, `decrement`, `reset`). Each CRUD method has one
hand-maintained `@overload` per helper domain, so callers get fully typed inputs and outputs despite
the single generic implementation underneath.

Examples:
    ```python
    # List existing helpers
    records = await self.api.helpers.list("input_boolean")

    # Create a helper (typed params in, typed record out)
    record = await self.api.helpers.create(CreateInputBooleanParams(name="vacation_mode", initial=True))

    # Update a helper
    updated = await self.api.helpers.update(record.id, UpdateInputBooleanParams(initial=False))

    # Delete a helper
    await self.api.helpers.delete("input_boolean", record.id)

    # Counter shortcuts (operate on live entity state, not stored config)
    await self.api.helpers.increment("counter.motion_count")
    ```
"""

import builtins
import typing
from typing import Any, Literal, TypeVar, overload

from hassette_wire import LogLevel
from pydantic import BaseModel

from hassette.api.writes import ApiWrite, WsRequest
from hassette.api.ws_calls import expect_dict, expect_list
from hassette.exceptions import CommandRejectedError
from hassette.models.helpers import (
    CounterRecord,
    CreateCounterParams,
    CreateInputBooleanParams,
    CreateInputButtonParams,
    CreateInputDatetimeParams,
    CreateInputNumberParams,
    CreateInputSelectParams,
    CreateInputTextParams,
    CreateTimerParams,
    InputBooleanRecord,
    InputButtonRecord,
    InputDatetimeRecord,
    InputNumberRecord,
    InputSelectRecord,
    InputTextRecord,
    TimerRecord,
    UpdateCounterParams,
    UpdateInputBooleanParams,
    UpdateInputButtonParams,
    UpdateInputDatetimeParams,
    UpdateInputNumberParams,
    UpdateInputSelectParams,
    UpdateInputTextParams,
    UpdateTimerParams,
)
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready

if typing.TYPE_CHECKING:
    from hassette import Hassette
    from hassette.api.api import Api

HelperDomain = Literal[
    "input_boolean",
    "input_number",
    "input_text",
    "input_select",
    "input_datetime",
    "input_button",
    "counter",
    "timer",
]
"""Literal union of all helper domain strings supported by `HelperClient`."""

_DispatchT = TypeVar("_DispatchT")

# Maps Create*Params type -> (domain_string, Record type).
CREATE_DISPATCH: dict[type[BaseModel], tuple[str, type[BaseModel]]] = {
    CreateInputBooleanParams: ("input_boolean", InputBooleanRecord),
    CreateInputNumberParams: ("input_number", InputNumberRecord),
    CreateInputTextParams: ("input_text", InputTextRecord),
    CreateInputSelectParams: ("input_select", InputSelectRecord),
    CreateInputDatetimeParams: ("input_datetime", InputDatetimeRecord),
    CreateInputButtonParams: ("input_button", InputButtonRecord),
    CreateCounterParams: ("counter", CounterRecord),
    CreateTimerParams: ("timer", TimerRecord),
}

# Maps Update*Params type -> (domain_string, Record type)
UPDATE_DISPATCH: dict[type[BaseModel], tuple[str, type[BaseModel]]] = {
    UpdateInputBooleanParams: ("input_boolean", InputBooleanRecord),
    UpdateInputNumberParams: ("input_number", InputNumberRecord),
    UpdateInputTextParams: ("input_text", InputTextRecord),
    UpdateInputSelectParams: ("input_select", InputSelectRecord),
    UpdateInputDatetimeParams: ("input_datetime", InputDatetimeRecord),
    UpdateInputButtonParams: ("input_button", InputButtonRecord),
    UpdateCounterParams: ("counter", CounterRecord),
    UpdateTimerParams: ("timer", TimerRecord),
}

# Maps domain string -> Record type (for list()). Derived from UPDATE_DISPATCH.
DOMAIN_DISPATCH: dict[str, type[BaseModel]] = dict(UPDATE_DISPATCH.values())

# Maps domain string -> WS id key name (for update() and delete()). HA's helper storage collections
# name the id key after the domain, so it is always "{domain}_id".
ID_KEYS: dict[str, str] = {domain: f"{domain}_id" for domain in DOMAIN_DISPATCH}


def dispatch_on_params_type(table: dict[type, _DispatchT], params: object) -> _DispatchT:
    """Look up ``type(params)`` in a params-type dispatch table, exact type only.

    Raises:
        TypeError: If ``type(params)`` is not a key of ``table`` (subclasses are not matched).
    """
    try:
        return table[type(params)]
    except KeyError:
        raise TypeError(
            f"Unsupported helper params type {type(params).__name__}; "
            "pass one of the Create*Params / Update*Params models"
        ) from None


def dispatch_on_domain(table: dict[str, _DispatchT], domain: str) -> _DispatchT:
    """Look up a helper domain string in a domain dispatch table.

    Raises:
        ValueError: If ``domain`` is not a key of ``table``.
    """
    try:
        return table[domain]
    except KeyError:
        raise ValueError(f"Unknown helper domain {domain!r}; expected one of {sorted(table)}") from None


def merge_update(stored: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    """Return the full item an update sends: ``stored`` with the caller's ``fields`` laid over it.

    HA validates an update against the domain's full schema and replaces the stored item, so a
    partial payload would be rejected for a missing required field or drop the fields it leaves
    out. ``id`` is left out because the update command names the helper by its ``{domain}_id``
    key. ``None`` values are left out so HA applies its default: that is how a caller's explicit
    ``None`` clears an optional field (a required one is then rejected by HA).
    """
    return {k: v for k, v in (stored | fields).items() if k != "id" and v is not None}


def helper_rejection(exc: CommandRejectedError, request: WsRequest) -> CommandRejectedError:
    """A helper command's rejection, naming the command and the fields it sent.

    Only field names go in the message: values may be sensitive (``input_text.initial`` on a password-mode
    helper) and would leak into application logs. ``code`` and ``original_data`` are kept, so callers can
    still branch on ``e.code`` and inspect the full payload where they need it.
    """
    command = request.payload["type"]
    field_names = sorted(key for key in request.payload if key != "type")
    return CommandRejectedError(
        f"{command} failed (fields: {field_names}): {exc}", code=exc.code, original_data=exc.original_data
    )


async def fetch_stored_items(api: "Api", domain: str) -> list[Any]:
    """Return the raw stored items of ``domain`` from HA's ``<domain>/list`` command.

    A read, so it may be re-sent on a response timeout; helper writes go through ``Api.send_write``. Only a
    rejection is rewrapped (``helper_rejection``); a disconnect or timeout propagates unchanged.
    """
    command = f"{domain}/list"
    try:
        items = await api.ws_send_and_wait(type=command)
    except CommandRejectedError as exc:
        raise helper_rejection(exc, WsRequest({"type": command})) from exc
    return expect_list(items, command)


class HelperClient(Resource):
    """Client for CRUD operations on Home Assistant helper entities.

    Exposes generic CRUD methods (`list`, `create`, `update`, `delete`) over every `HelperDomain`,
    plus counter shortcuts (`increment`, `decrement`, `reset`). Each CRUD method dispatches to the
    correct HA WebSocket command and record type via a lookup table, with hand-maintained `@overload`
    declarations providing full static typing.
    """

    _api: "Api"

    def __init__(self, hassette: "Hassette", *, api: "Api", parent: Resource | None = None) -> None:
        self._api = api  # set first: Resource.__init__ reads config_log_level, which delegates to it
        super().__init__(hassette, parent=parent)

    async def on_initialize(self) -> None:
        """Mark the helper client ready; it delegates every call to its parent ``Api`` and needs no setup."""
        mark_ready(self, reason="Helper client initialized")

    @property
    def config_log_level(self) -> LogLevel:
        """Return the parent ``Api``'s log level; helper calls are API traffic."""
        return self._api.config_log_level

    # builtins.list: the method name "list" shadows the builtin in the class body,
    # so bare list[...] in annotations resolves to the method on Python < 3.14.

    @overload
    async def list(self, domain: Literal["input_boolean"]) -> builtins.list[InputBooleanRecord]: ...
    @overload
    async def list(self, domain: Literal["input_number"]) -> builtins.list[InputNumberRecord]: ...
    @overload
    async def list(self, domain: Literal["input_text"]) -> builtins.list[InputTextRecord]: ...
    @overload
    async def list(self, domain: Literal["input_select"]) -> builtins.list[InputSelectRecord]: ...
    @overload
    async def list(self, domain: Literal["input_datetime"]) -> builtins.list[InputDatetimeRecord]: ...
    @overload
    async def list(self, domain: Literal["input_button"]) -> builtins.list[InputButtonRecord]: ...
    @overload
    async def list(self, domain: Literal["counter"]) -> builtins.list[CounterRecord]: ...
    @overload
    async def list(self, domain: Literal["timer"]) -> builtins.list[TimerRecord]: ...

    async def list(self, domain: HelperDomain) -> builtins.list[Any]:
        """List all stored helpers for a given domain.

        Args:
            domain: The helper domain to list (e.g. "input_boolean", "counter").

        Returns:
            List of domain-specific Record instances representing stored configs.

        Raises:
            ValueError: If ``domain`` is not a supported helper domain.
        """
        record_type = dispatch_on_domain(DOMAIN_DISPATCH, domain)
        items = await fetch_stored_items(self._api, domain)
        self.logger.debug("Listed %d %s helpers", len(items), domain)
        return [record_type.model_validate(item) for item in items]

    @overload
    async def create(self, params: CreateInputBooleanParams) -> InputBooleanRecord: ...
    @overload
    async def create(self, params: CreateInputNumberParams) -> InputNumberRecord: ...
    @overload
    async def create(self, params: CreateInputTextParams) -> InputTextRecord: ...
    @overload
    async def create(self, params: CreateInputSelectParams) -> InputSelectRecord: ...
    @overload
    async def create(self, params: CreateInputDatetimeParams) -> InputDatetimeRecord: ...
    @overload
    async def create(self, params: CreateInputButtonParams) -> InputButtonRecord: ...
    @overload
    async def create(self, params: CreateCounterParams) -> CounterRecord: ...
    @overload
    async def create(self, params: CreateTimerParams) -> TimerRecord: ...

    async def create(self, params: BaseModel) -> BaseModel:
        """Create a new helper.

        Args:
            params: Parameters for the new helper. The concrete type determines the domain
                and the return type via overload resolution.

        Returns:
            The stored record returned by Home Assistant.

        Raises:
            TypeError: If ``params`` is not exactly one of the ``Create*Params`` models (subclasses
                are not supported).
        """
        domain, record_type = dispatch_on_params_type(CREATE_DISPATCH, params)
        fields = params.model_dump(exclude_unset=True)
        write = ApiWrite(
            kind="helper_create",
            operation=domain,
            data=fields or None,
            request=WsRequest({**fields, "type": f"{domain}/create"}),
        )
        response = await self._api.send_write(write, on_rejected=helper_rejection)
        record = record_type.model_validate(expect_dict(response, f"{domain}/create"))
        self.logger.info("Created %s helper %r", domain, record.id)  # pyright: ignore[reportAttributeAccessIssue]
        return record

    @overload
    async def update(self, helper_id: str, params: UpdateInputBooleanParams) -> InputBooleanRecord: ...
    @overload
    async def update(self, helper_id: str, params: UpdateInputNumberParams) -> InputNumberRecord: ...
    @overload
    async def update(self, helper_id: str, params: UpdateInputTextParams) -> InputTextRecord: ...
    @overload
    async def update(self, helper_id: str, params: UpdateInputSelectParams) -> InputSelectRecord: ...
    @overload
    async def update(self, helper_id: str, params: UpdateInputDatetimeParams) -> InputDatetimeRecord: ...
    @overload
    async def update(self, helper_id: str, params: UpdateInputButtonParams) -> InputButtonRecord: ...
    @overload
    async def update(self, helper_id: str, params: UpdateCounterParams) -> CounterRecord: ...
    @overload
    async def update(self, helper_id: str, params: UpdateTimerParams) -> TimerRecord: ...

    async def update(self, helper_id: str, params: BaseModel) -> BaseModel:
        """Update an existing helper.

        Args:
            helper_id: The helper's storage id (the record's ``id`` field), not its
                ``entity_id``. Pass ``"vacation_mode"``, not ``"input_boolean.vacation_mode"``.
                The two often look alike but are not guaranteed to match (renaming the entity
                changes only the ``entity_id``); look the id up with ``list(domain)``.
            params: Fields to update. Fields you don't set keep their stored value. An optional
                field set to ``None`` is cleared back to Home Assistant's default; a required one
                (``name``, ``input_number``'s ``min``/``max``, ``input_select``'s ``options``) is
                rejected. The concrete type determines the domain and the return type via overload
                resolution.

        Returns:
            The updated stored record.

        Raises:
            TypeError: If ``params`` is not exactly one of the ``Update*Params`` models (subclasses
                are not supported).
            CommandRejectedError: With ``code="not_found"`` if no helper with ``helper_id`` is
                stored (raised before anything is sent), or HA's own code if it rejects the
                merged record.
            CommandNotSentError: If the update was never sent, including when the read of the
                stored helper got no answer (that read's error is the ``__cause__``).
        """
        domain, record_type = dispatch_on_params_type(UPDATE_DISPATCH, params)
        id_key = dispatch_on_domain(ID_KEYS, domain)
        fields = params.model_dump(exclude_unset=True)
        # The write records the caller's change, not the full item merge_update sends.
        write = ApiWrite(
            kind="helper_update",
            operation=domain,
            target={"helper_id": [helper_id]},
            data=fields or None,
        )

        async def merged_update() -> WsRequest:
            # Raw items rather than parsed Records, so fields Hassette doesn't model survive the merge.
            items = await fetch_stored_items(self._api, domain)
            stored = next((item for item in items if isinstance(item, dict) and item.get("id") == helper_id), None)
            if stored is None:
                # Raised before sending, so send_write records the write as not sent.
                raise CommandRejectedError(f"{domain} helper {helper_id!r} not found", code="not_found")
            return WsRequest({**merge_update(stored, fields), id_key: helper_id, "type": f"{domain}/update"})

        response = await self._api.send_write(write, prepare=merged_update, on_rejected=helper_rejection)
        record = record_type.model_validate(expect_dict(response, f"{domain}/update"))
        self.logger.info("Updated %s helper %r", domain, helper_id)
        return record

    @overload
    async def delete(self, domain: Literal["input_boolean"], helper_id: str) -> None: ...
    @overload
    async def delete(self, domain: Literal["input_number"], helper_id: str) -> None: ...
    @overload
    async def delete(self, domain: Literal["input_text"], helper_id: str) -> None: ...
    @overload
    async def delete(self, domain: Literal["input_select"], helper_id: str) -> None: ...
    @overload
    async def delete(self, domain: Literal["input_datetime"], helper_id: str) -> None: ...
    @overload
    async def delete(self, domain: Literal["input_button"], helper_id: str) -> None: ...
    @overload
    async def delete(self, domain: Literal["counter"], helper_id: str) -> None: ...
    @overload
    async def delete(self, domain: Literal["timer"], helper_id: str) -> None: ...

    async def delete(self, domain: HelperDomain, helper_id: str) -> None:
        """Delete a helper.

        Args:
            domain: The helper domain (e.g. "input_boolean", "counter").
            helper_id: The helper's storage id (the record's ``id`` field), not its
                ``entity_id``. Pass ``"vacation_mode"``, not ``"input_boolean.vacation_mode"``.
                The two often look alike but are not guaranteed to match (renaming the entity
                changes only the ``entity_id``); look the id up with ``list(domain)``.

        Raises:
            ValueError: If ``domain`` is not a supported helper domain.
        """
        id_key = dispatch_on_domain(ID_KEYS, domain)
        write = ApiWrite(
            kind="helper_delete",
            operation=domain,
            target={"helper_id": [helper_id]},
            request=WsRequest({"type": f"{domain}/delete", id_key: helper_id}),
        )
        await self._api.send_write(write, on_rejected=helper_rejection)
        self.logger.info("Deleted %s helper %r", domain, helper_id)

    async def increment(self, entity_id: str) -> None:
        """Increment a counter entity's current value (live state, not stored config).

        Args:
            entity_id: The entity ID of the counter (e.g. ``"counter.motion_count"``).
        """
        await self._counter_action("increment", entity_id)

    async def decrement(self, entity_id: str) -> None:
        """Decrement a counter entity's current value (live state, not stored config).

        Args:
            entity_id: The entity ID of the counter (e.g. ``"counter.motion_count"``).
        """
        await self._counter_action("decrement", entity_id)

    async def reset(self, entity_id: str) -> None:
        """Reset a counter entity's value to its configured initial (live state, not stored config).

        Args:
            entity_id: The entity ID of the counter (e.g. ``"counter.motion_count"``).
        """
        await self._counter_action("reset", entity_id)

    async def _counter_action(self, action: Literal["increment", "decrement", "reset"], entity_id: str) -> None:
        """Call a counter service action on a counter entity.

        Counters get shortcuts because "increment on every event" is a common call. They use
        ``wait_for_ack=True`` because HA rejects ``return_response`` for counter actions, and the ack
        wait sends each call exactly once.

        Args:
            action: The counter service to call.
            entity_id: The entity ID of the counter (e.g. ``"counter.motion_count"``).
        """
        await self._api.call_service("counter", action, target={"entity_id": entity_id}, wait_for_ack=True)
        self.logger.debug("Counter %s %r", action, entity_id)
