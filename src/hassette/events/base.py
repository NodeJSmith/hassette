import uuid
from dataclasses import dataclass, field
from typing import Any, Generic, Literal, TypeAlias, TypeVar

from whenever import ZonedDateTime

from hassette.types import PayloadT, Topic

DataT = TypeVar("DataT", covariant=True)
"""Represents the data type within an event payload."""


@dataclass(frozen=True, slots=True)
class EventPayload(Generic[DataT]):  # noqa: UP046 - PEP 695 infers invariance (3.13+ dataclass __replace__)
    """Base payload with typed data."""

    data: DataT
    """The actual event data."""

    event_id: str = field(default="", kw_only=True)
    """Unique identifier for this event.

    Subclasses set this: HassPayload from the HA context, HassettePayload per instance.
    """

    origin: str = field(default="UNKNOWN", kw_only=True)
    """Origin of the event.

    Subclasses set this: HassPayload from the HA event, HassettePayload always to "HASSETTE".
    """


@dataclass(frozen=True, slots=True)
class HassContext:
    """Structure for the context of a Home Assistant event."""

    id: str
    parent_id: str | None
    user_id: str | None


@dataclass(frozen=True, slots=True, repr=False)
class HassPayload(EventPayload[DataT]):
    """Home Assistant event payload with additional metadata."""

    event_type: str
    """Type of the event, e.g., 'state_changed', 'call_service', etc."""

    data: DataT
    """The actual event data from Home Assistant."""

    # Subclass payloads redeclare base fields to give them their own docstrings and to narrow
    # types (``origin`` here becomes a Literal); ``event_id`` is derived from ``context.id`` in
    # ``__post_init__``. Redeclaring ``origin`` without a default drops the base field's kw_only
    # default, but pyright still treats it as defaulted: it reports ``origin`` as missing a
    # default and the required fields after it as following a defaulted field. At runtime all
    # three are plain required fields, so the suppressions below cover a pyright modelling gap.
    origin: Literal["LOCAL", "REMOTE"]  # pyright: ignore[reportGeneralTypeIssues]
    """Origin of the event, either 'LOCAL' or 'REMOTE'."""

    time_fired: ZonedDateTime  # pyright: ignore[reportGeneralTypeIssues]
    """The time the event was fired."""

    context: HassContext  # pyright: ignore[reportGeneralTypeIssues]
    """The context of the event."""

    def __post_init__(self) -> None:
        object.__setattr__(self, "event_id", self.context.id)

    @property
    def entity_id(self) -> str | None:
        """Return the entity_id if present in the data."""
        return getattr(self.data, "entity_id", None)

    @property
    def domain(self) -> str | None:
        """Return the domain if present in the data."""
        domain = getattr(self.data, "domain", None)
        if domain is not None:
            return domain

        entity_id = self.entity_id
        if entity_id:
            return entity_id.split(".")[0]
        return None

    @property
    def service(self) -> str | None:
        """Return the service if present in the data."""
        return getattr(self.data, "service", None)

    def __repr__(self) -> str:
        if self.entity_id:
            return f"HassPayload(event_type={self.event_type}, entity_id={self.entity_id}, event_id={self.event_id})"

        return f"HassPayload(event_type={self.event_type}, event_id={self.event_id})"


@dataclass(frozen=True, slots=True, repr=False)
class HassettePayload(EventPayload[DataT]):
    """Hassette event payload with additional metadata."""

    data: DataT
    """The actual event data."""

    event_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    """Unique identifier for this payload instance (UUID4), generated at construction time.

    The bus shares one payload instance with all matched listeners, so all handlers
    for the same event see the same ``event_id``.
    """

    time_fired: ZonedDateTime = field(default_factory=lambda: ZonedDateTime.now("UTC"))
    """The time the event was fired, defaulting to the current UTC time at construction."""

    origin: str = field(default="HASSETTE", init=False)
    """Origin of the event, always 'HASSETTE' for framework-generated events."""

    def __repr__(self) -> str:
        return f"HassettePayload(event_id={self.event_id}, time_fired={self.time_fired})"


@dataclass(frozen=True, slots=True, repr=False)
class Event(Generic[PayloadT]):  # noqa: UP046 - PEP 695 infers invariance (3.13+ dataclass __replace__)
    """Base event with strongly typed payload."""

    topic: Topic | str
    """Topic of the event."""

    payload: PayloadT
    """The event payload."""

    websocket_generation: int | None = field(default=None, kw_only=True)
    """The WebSocket connection generation this event was observed under, or None.

    `Event` is frozen, but the WebSocket layer sets this once after construction via
    `hassette.events.metadata.stamp_websocket_generation`. Nothing else should write it.
    """

    def __repr__(self) -> str:
        return f"{type(self).__name__}(topic={self.topic!s}, payload={self.payload})"


AnyEvent: TypeAlias = Event[EventPayload[Any]]  # noqa: UP040 - public: stays usable as a class at runtime
"""An event with any payload type.

Use instead of bare `Event` or `Event[Any]` so `event.payload` is still known to be an `EventPayload`.
"""
