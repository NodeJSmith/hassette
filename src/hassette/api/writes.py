"""What a named ``Api`` write is: the description its method builds and ``Api.send_write`` sends.

Every named write (``call_service``, ``fire_event``, ``set_state``, ``delete_entity`` and the helper
``create``/``update``/``delete``) builds one :class:`ApiWrite` and hands it to ``Api.send_write``, which records it
(``api_writes``, spec 149) and sends it over the transport its wire request names.

The description carries two copies of what the caller passed, on purpose. ``target`` and ``data`` are what the
record stores, taken from the caller's own payload so a ``SecretStr`` stays masked. The wire request is what Home
Assistant receives: secrets unwrapped, and for ``set_state`` and helper ``update`` the merged body rather than the
caller's change. It is kept out of ``repr`` and equality, so a log line or an assertion diff never prints it.

Home Assistant merges a service call's ``target`` into its service data, so the same call can name its entities
either way. A write record stores the ids Home Assistant acts on in one ``target`` column, whichever way they were
passed, and the rest of the service data as ``data`` (spec 149 D3).
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from hassette_wire import ApiWriteKind

SERVICE_TARGET_KEYS = ("entity_id", "device_id", "area_id", "floor_id", "label_id")
"""Home Assistant's service-call target keys, lifted into a write's ``target`` wherever the caller passed them."""


@dataclass(frozen=True, slots=True)
class WsRequest:
    """A WebSocket write as Home Assistant receives it."""

    payload: dict[str, Any] = field(repr=False)
    """The JSON message, ``type`` included, with secrets unwrapped."""
    wait: bool = True
    """Whether the caller waits for Home Assistant's result. False only for ``call_service`` without
    ``return_response`` or ``wait_for_ack``: nobody waits, so a rejection is logged as a WARNING instead of raised.
    Waiting with or without response data is the payload's own ``return_response``."""


@dataclass(frozen=True, slots=True)
class RestRequest:
    """A REST write as Home Assistant receives it."""

    method: str
    path: str
    """Relative to the API root, e.g. ``states/light.kitchen``."""
    body: dict[str, Any] | None = field(default=None, repr=False)
    parse_json: bool = False
    """Whether the write's result is the parsed JSON body (``set_state``, whose record also takes its
    ``context_id`` from the body) or the response itself (``delete_entity``, which checks the status after the
    write is recorded as a success)."""


WireRequest = WsRequest | RestRequest
"""What goes on the wire for one write."""


@dataclass(frozen=True, slots=True)
class ApiWrite:
    """One named write: what is recorded about it, and what is sent."""

    kind: ApiWriteKind
    operation: str | None
    """``domain.service``, the event type, or the helper domain; None for ``set_state`` and ``delete_entity``."""
    target: dict[str, list[str]] | None = None
    """The normalized target (``service_call_target``), or the helper id or entity id the write acts on."""
    data: Any = None
    """Everything else the caller passed, from the caller's own payload (``SecretStr`` still wrapped)."""
    request: WireRequest | None = field(default=None, repr=False, compare=False)
    """What is sent, and so how: its type picks the transport. None for a write that reads first, whose
    ``prepare`` callable builds it (``Api.send_write``)."""


def service_call_target(
    target: Mapping[str, Any] | None, service_data: Mapping[str, Any]
) -> dict[str, list[str]] | None:
    """The ids a service call acts on, merged the way Home Assistant merges them.

    Home Assistant copies ``target`` into the service data, so a key in ``target`` replaces the same key passed
    as service data. ``entity_id`` values are split on commas, stripped and lowercased, as Home Assistant's
    entity-id validator does; the other keys only become lists.
    """
    merged: dict[str, list[str]] = {}
    for key in SERVICE_TARGET_KEYS:
        if target is not None and target.get(key) is not None:
            value = target[key]
        elif service_data.get(key) is not None:
            value = service_data[key]
        else:
            continue
        merged[key] = target_ids(key, value)
    return merged or None


def target_ids(key: str, value: Any) -> list[str]:
    """One target key's value as a list of ids."""
    is_scalar = isinstance(value, str) or not isinstance(value, list | tuple)
    items = [value] if is_scalar else list(value)
    if key != "entity_id":
        return [str(item) for item in items]
    ids: list[str] = []
    for item in items:
        ids.extend(part.strip().lower() for part in str(item).split(",") if part.strip())
    return ids


def service_call_data(service_data: Mapping[str, Any]) -> dict[str, Any] | None:
    """The service data without the target keys ``service_call_target`` lifted out; None when nothing is left."""
    rest = {key: value for key, value in service_data.items() if key not in SERVICE_TARGET_KEYS}
    return rest or None
