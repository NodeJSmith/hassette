from collections.abc import Mapping
from dataclasses import MISSING, dataclass, field, fields
from logging import getLogger
from typing import TYPE_CHECKING, Any, Generic, TypeAlias

from hassette.const import MISSING_VALUE
from hassette.events.base import AnyEvent, Event, HassContext, HassPayload
from hassette.exceptions import HassetteError
from hassette.types import StateT, Topic
from hassette.utils.date_utils import convert_datetime_str_to_tz

from .raw import HassEventEnvelopeDict, HassStateDict

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

    from hassette.const.misc import FalseySentinel

LOGGER = getLogger(__name__)

HASS_EVENT_TOPIC_PREFIX = "hass.event."
"""Prefix of every Home Assistant event topic; the event type follows it."""


reported_unknown_keys: set[tuple[str, str]] = set()
"""(class name, key) pairs already logged by ``construct_ignoring_unknown_keys``.

Process-global on purpose: a new Home Assistant key is reported once per process, not once per event.
"""


@dataclass(slots=True, frozen=True)
class CallServicePayload:
    """Payload for a call_service event in Home Assistant."""

    domain: str
    service: str
    service_data: dict[str, Any] = field(default_factory=dict)
    service_call_id: str | None = None
    """Documented by Home Assistant, rarely sent."""


@dataclass(slots=True, frozen=True)
class ComponentLoadedPayload:
    """Payload for a component_loaded event in Home Assistant."""

    component: str


@dataclass(slots=True, frozen=True)
class ServiceRegisteredPayload:
    """Payload for a service_registered event in Home Assistant."""

    domain: str
    service: str


@dataclass(slots=True, frozen=True)
class ServiceRemovedPayload:
    """Payload for a service_removed event in Home Assistant."""

    domain: str
    service: str


@dataclass(slots=True, frozen=True)
class LogbookEntryPayload:
    """Payload for a logbook_entry event in Home Assistant."""

    name: str
    message: str
    domain: str | None = None
    entity_id: str | None = None


@dataclass(slots=True, frozen=True)
class UserAddedPayload:
    """Payload for a user_added event in Home Assistant."""

    user_id: str


@dataclass(slots=True, frozen=True)
class UserRemovedPayload:
    """Payload for a user_removed event in Home Assistant."""

    user_id: str


@dataclass(slots=True, frozen=True)
class AutomationTriggeredPayload:
    """Payload for an automation_triggered event in Home Assistant."""

    name: str
    entity_id: str
    source: str | None = None
    """Where the trigger came from. Sent by Home Assistant but not listed in its automation_triggered event docs."""

    item_id: str | None = None
    """The automation's config ID (its ``id:`` in YAML). Sent by Home Assistant 2026.11 and later."""

    run_id: str | None = None
    """Identifier of this automation run, matching its trace. Sent by Home Assistant 2026.11 and later."""


@dataclass(slots=True, frozen=True)
class ScriptStartedPayload:
    """Payload for a script_started event in Home Assistant."""

    name: str
    entity_id: str

    item_id: str | None = None
    """The script's config ID (its key in YAML). Sent by Home Assistant 2026.11 and later."""

    run_id: str | None = None
    """Identifier of this script run, matching its trace. Sent by Home Assistant 2026.11 and later."""


@dataclass(slots=True, frozen=True)
class HassetteMessagePayload:
    """Payload for a message sent with the hass-hassette integration's ``hassette.send`` action."""

    name: str
    """What the message is; apps match on it to decide whether to act."""

    data: dict[str, Any] = field(default_factory=dict)
    """Extra values sent with the message. Defaults to ``{}`` when the message carries none."""


@dataclass(slots=True, frozen=True)
class RawStateChangePayload:
    """Payload for a state_changed event in Home Assistant."""

    entity_id: str
    """The entity ID of the entity that changed state."""

    old_state: HassStateDict | None
    """The previous state of the entity before it changed. ``None`` if the state is set for the first time."""

    new_state: HassStateDict | None
    """The new state of the entity. ``None`` if the state has been removed.

    Shared with the state cache and every other handler for this event, so treat it as read-only.
    """

    @property
    def state_value_has_changed(self) -> bool:
        """Check if the state value has changed between old and new states.

        Appropriately handles cases where either state may be None.

        Returns:
            True if the state value has changed, False otherwise.
        """
        return self.old_state_value != self.new_state_value

    @property
    def new_state_value(self) -> "Any | FalseySentinel":
        """Return the value of the new state, or MISSING_VALUE if not present."""
        return self.new_state.get("state") if self.new_state is not None else MISSING_VALUE

    @property
    def old_state_value(self) -> "Any | FalseySentinel":
        """Return the value of the old state, or MISSING_VALUE if not present."""
        return self.old_state.get("state") if self.old_state is not None else MISSING_VALUE

    @property
    def has_new_state(self) -> bool:
        """Check if the new state is not None - not a TypeGuard."""
        return self.new_state is not None

    @property
    def has_old_state(self) -> bool:
        """Check if the old state is not None - not a TypeGuard."""
        return self.old_state is not None

    @property
    def domain(self) -> str:
        """Extract the domain from the entity_id."""
        return self.entity_id.split(".", 1)[0]


@dataclass(slots=True, frozen=True)
class TypedStateChangePayload(Generic[StateT]):  # noqa: UP046 - PEP 695 infers invariance (3.13+ dataclass __replace__)
    """Payload for a state_changed event in Home Assistant, with typed state data."""

    entity_id: str
    """The entity ID of the entity that changed state."""

    old_state: StateT | None
    """The previous state of the entity before it changed. ``None`` if the state is set for the first time."""

    new_state: StateT | None
    """The new state of the entity. ``None`` if the state has been removed."""

    @property
    def domain(self) -> str:
        """Extract the domain from the entity_id."""
        return self.entity_id.split(".", 1)[0]


class RawStateChangeEvent(Event[HassPayload[RawStateChangePayload]]):
    """Event representing a state change in Home Assistant, with raw state data.

    ``payload.data.new_state`` is the same dict object the state cache stores, and every handler for the event
    receives it. Don't mutate it (or ``old_state``): copy it first if you need a changed version.
    """


class TypedStateChangeEvent(Event[HassPayload[TypedStateChangePayload[StateT]]]):
    """Event representing a state change in Home Assistant, with typed state data.

    Handlers receive it through the ``D.TypedStateChangeEvent[T]`` dependency annotation, which converts
    the raw event's state dicts into ``T`` instances. Import this class to name or ``isinstance``-check
    the event that annotation produces.
    """


class CallServiceEvent(Event[HassPayload[CallServicePayload]]):
    """Event representing a service call in Home Assistant."""


class ComponentLoadedEvent(Event[HassPayload[ComponentLoadedPayload]]):
    """Event representing a component loaded in Home Assistant."""


class ServiceRegisteredEvent(Event[HassPayload[ServiceRegisteredPayload]]):
    """Event representing a service registered in Home Assistant."""


class ServiceRemovedEvent(Event[HassPayload[ServiceRemovedPayload]]):
    """Event representing a service removed in Home Assistant."""


class LogbookEntryEvent(Event[HassPayload[LogbookEntryPayload]]):
    """Event representing a logbook entry in Home Assistant."""


class UserAddedEvent(Event[HassPayload[UserAddedPayload]]):
    """Event representing a user added in Home Assistant."""


class UserRemovedEvent(Event[HassPayload[UserRemovedPayload]]):
    """Event representing a user removed in Home Assistant."""


class AutomationTriggeredEvent(Event[HassPayload[AutomationTriggeredPayload]]):
    """Event representing an automation triggered in Home Assistant."""


class ScriptStartedEvent(Event[HassPayload[ScriptStartedPayload]]):
    """Event representing a script started in Home Assistant."""


class HassetteMessageEvent(Event[HassPayload[HassetteMessagePayload]]):
    """A message sent to hassette apps with the hass-hassette integration's ``hassette.send`` action."""


HassEvent: TypeAlias = Event[HassPayload[Any]]  # noqa: UP040 - public: stays usable as a class at runtime
"""Alias for Home Assistant events."""


HASS_EVENT_TYPES: "dict[str, tuple[Topic, type[HassEvent], type[DataclassInstance]]]" = {
    "state_changed": (Topic.HASS_EVENT_STATE_CHANGED, RawStateChangeEvent, RawStateChangePayload),
    "call_service": (Topic.HASS_EVENT_CALL_SERVICE, CallServiceEvent, CallServicePayload),
    "component_loaded": (Topic.HASS_EVENT_COMPONENT_LOADED, ComponentLoadedEvent, ComponentLoadedPayload),
    "service_registered": (Topic.HASS_EVENT_SERVICE_REGISTERED, ServiceRegisteredEvent, ServiceRegisteredPayload),
    "service_removed": (Topic.HASS_EVENT_SERVICE_REMOVED, ServiceRemovedEvent, ServiceRemovedPayload),
    "logbook_entry": (Topic.HASS_EVENT_LOGBOOK_ENTRY, LogbookEntryEvent, LogbookEntryPayload),
    "user_added": (Topic.HASS_EVENT_USER_ADDED, UserAddedEvent, UserAddedPayload),
    "user_removed": (Topic.HASS_EVENT_USER_REMOVED, UserRemovedEvent, UserRemovedPayload),
    "automation_triggered": (
        Topic.HASS_EVENT_AUTOMATION_TRIGGERED,
        AutomationTriggeredEvent,
        AutomationTriggeredPayload,
    ),
    "script_started": (Topic.HASS_EVENT_SCRIPT_STARTED, ScriptStartedEvent, ScriptStartedPayload),
    "hassette_message": (Topic.HASS_EVENT_HASSETTE_MESSAGE, HassetteMessageEvent, HassetteMessagePayload),
}
"""Home Assistant event types with a typed event: event type -> (topic, event class, payload class).

Any other event type becomes a generic ``Event`` on ``HASS_EVENT_TOPIC_PREFIX + event_type`` with its raw data.
"""


class MissingPayloadFieldsError(HassetteError):
    """A typed Home Assistant payload can't be built because the event data lacks required fields.

    Carries only the payload class name and the field names, never values, so the dispatch-failure log can
    name them without quoting Home Assistant data.
    """

    def __init__(self, payload_name: str, missing: tuple[str, ...]) -> None:
        super().__init__(f"{payload_name} is missing required field(s): {', '.join(missing)}")
        self.payload_name = payload_name
        self.missing = missing


def construct_ignoring_unknown_keys[DataclassT: "DataclassInstance"](
    cls: type[DataclassT], data: Mapping[str, Any]
) -> DataclassT:
    """Construct dataclass ``cls`` from ``data``, ignoring keys ``cls`` doesn't declare.

    Home Assistant adds keys to event data and contexts between releases. Dropping the ones a payload doesn't
    know keeps a new key from failing every event of that type. Each dropped key name is logged once at debug
    level; values are never logged, since they can carry user data.

    Raises:
        MissingPayloadFieldsError: If ``data`` lacks a field ``cls`` requires.
    """
    known = {f.name for f in fields(cls)}
    unknown = [key for key in data if key not in known]
    if not unknown:
        return construct_or_name_missing(cls, data)  # common case: skip copying the dict on every event

    for key in unknown:
        if (cls.__name__, key) not in reported_unknown_keys:
            reported_unknown_keys.add((cls.__name__, key))
            LOGGER.debug(
                "Ignoring unknown key %r in %s from Home Assistant",
                key,
                cls.__name__,
                extra={"payload": cls.__name__, "key": key},
            )
    return construct_or_name_missing(cls, {k: v for k, v in data.items() if k in known})


def construct_or_name_missing[DataclassT: "DataclassInstance"](
    cls: type[DataclassT], data: Mapping[str, Any]
) -> DataclassT:
    """Construct ``cls`` from ``data``; when that fails for missing required fields, raise naming them."""
    try:
        return cls(**data)
    except TypeError as exc:
        missing = tuple(
            f.name
            for f in fields(cls)
            if f.init and f.name not in data and f.default is MISSING and f.default_factory is MISSING
        )
        if not missing:
            # Not a missing-field failure (e.g. a wrong-typed argument a custom __init__ rejects): keep it as is.
            raise
        raise MissingPayloadFieldsError(cls.__name__, missing) from exc


def create_event_from_hass(data: HassEventEnvelopeDict) -> AnyEvent:
    """Build an event from a Home Assistant websocket event envelope.

    Event types registered in ``HASS_EVENT_TYPES`` become their typed event with a typed payload. Any other event
    type becomes a generic ``Event`` on ``HASS_EVENT_TOPIC_PREFIX + event_type`` carrying the raw event data.

    Raises:
        ValueError: If the envelope's ``event_type`` is empty.
        MissingPayloadFieldsError: If the event context, or the data of a typed event, lacks a required field.
    """
    event = data["event"]
    event_type = event["event_type"]
    if not event_type:
        raise ValueError("Home Assistant event has an empty 'event_type'")

    event_data = event.get("data") or {}
    common_fields = {
        "event_type": event_type,
        "origin": event["origin"],
        "context": construct_ignoring_unknown_keys(HassContext, event["context"]),
        "time_fired": convert_datetime_str_to_tz(event["time_fired"]),
    }

    if event_type in HASS_EVENT_TYPES:
        topic, event_cls, payload_cls = HASS_EVENT_TYPES[event_type]
        data_obj = construct_ignoring_unknown_keys(payload_cls, event_data)
        return event_cls(topic=topic, payload=HassPayload(**common_fields, data=data_obj))

    return Event(topic=f"{HASS_EVENT_TOPIC_PREFIX}{event_type}", payload=HassPayload(**common_fields, data=event_data))
