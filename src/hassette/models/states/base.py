from contextlib import suppress
from decimal import Decimal
from inspect import get_annotations
from typing import Any, ClassVar, Generic, get_args

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator
from whenever import Time, TimeDelta, ZonedDateTime

import hassette.utils.date_utils as date_utils
from hassette.exceptions import NoDomainAnnotationError
from hassette.types import StateValueT
from hassette.utils.alias_utils import alias_groups, canonicalize_aliases

from .catalog import register_state_converter

# The value type of each base state class below. Generated entity wrappers name these as their value type.
StringStateValue = str | None
DateTimeStateValue = ZonedDateTime | None
TimeStateValue = Time | None
BoolStateValue = bool | None
NumericStateValue = int | float | Decimal | None


class Context(BaseModel):
    """Represents the context of a Home Assistant event."""

    model_config = ConfigDict(frozen=True)

    id: str | None = Field(default=None)
    """The context ID of the event."""

    parent_id: str | None = Field(default=None)
    """The parent context ID of the event, if any."""

    user_id: str | None = Field(default=None)
    """The user ID for who triggered the event."""


class AttributesBase(BaseModel):
    """Represents the attributes of a HomeAssistant state."""

    model_config = ConfigDict(extra="allow", arbitrary_types_allowed=True, coerce_numbers_to_str=True, frozen=True)

    icon: str | None = Field(default=None, repr=False)
    """The icon of the entity."""

    friendly_name: str | None = Field(default=None)
    """A friendly name for the entity."""

    device_class: str | None = Field(default=None)
    """The device class of the entity."""

    entity_id: list[str] | None = Field(default=None)
    """Entity IDs this entity is built from: a group's members, or the one source entity of a helper such as
    a threshold or trend sensor.
    """

    supported_features: int | float | None = Field(default=None)
    """Bitfield of supported features."""

    @property
    def extras(self) -> dict[str, Any]:
        """Integration-specific attributes not covered by the typed model."""
        return self.model_extra or {}

    def extra(self, key: str, default: Any = None) -> Any:
        """Get a single integration-specific attribute with a default."""
        return self.extras.get(key, default)

    def has_feature(self, flag: int) -> bool:
        """Check whether *flag* is set in :attr:`supported_features`."""
        if self.supported_features is None:
            return False
        return bool(int(self.supported_features) & flag)

    @field_validator("entity_id", mode="before")
    @classmethod
    def _wrap_single_entity_id(cls, value: Any) -> Any:
        """Wrap a lone entity ID in a list, since some integrations set this attribute to a plain string."""
        return [value] if isinstance(value, str) else value

    @model_validator(mode="before")
    @classmethod
    def _canonicalize_alias_keys(cls, values: Any) -> Any:
        """Collapse a field's alias spellings to one key, the highest-priority one present winning.

        Without this, a lower-priority alias also present in the input lands in ``model_extra`` and
        overrides the typed value in ``model_dump()``.
        """
        if not isinstance(values, dict):
            return values
        return canonicalize_aliases(values, alias_groups(cls))


class BaseState(BaseModel, Generic[StateValueT]):  # noqa: UP046 - PEP 695 infers invariance (type checkers miss model_config's frozen)
    """Represents a Home Assistant state object."""

    model_config = ConfigDict(extra="allow", arbitrary_types_allowed=True, coerce_numbers_to_str=True, frozen=True)

    value_type: ClassVar[type | tuple[type, ...]] = (str, type(None))
    """The Python type of the state value, e.g. bool for BinarySensorState."""

    accessor_hint: ClassVar[str | None] = None
    """Optional name of a dedicated ``StateManager`` accessor for this class, e.g.
    ``"numeric_sensor"``. Read by :meth:`get_domain`'s raise path so
    :class:`~hassette.exceptions.NoDomainAnnotationError` can point at the intended access path
    instead of only the generic message. ``None`` for every class except the four narrowed
    sensor-shape classes in ``models/states/sensor_shapes.py``, which deliberately do not
    re-declare ``domain`` and so always hit this raise path via ``self.states[<class>]``.
    """

    domain: str
    """The domain of the entity, e.g. 'light', 'sensor', etc."""

    entity_id: str = Field(...)
    """The full entity ID, e.g. 'light.living_room'."""

    last_changed: ZonedDateTime | None = Field(default=None)
    """Time the state changed in the state machine, not updated when only attributes change."""

    last_reported: ZonedDateTime | None = Field(default=None)
    """Time the state was written to the state machine, updated regardless of any changes to the state or
    state attributes.
    """

    last_updated: ZonedDateTime | None = Field(default=None)
    """Time the state or state attributes changed in the state machine, not updated if neither state nor state
    attributes changed.
    """

    context: Context = Field(repr=False)
    """The context of the state change."""

    is_unknown: bool = Field(default=False)
    """Whether the state is 'unknown'."""

    is_unavailable: bool = Field(default=False)
    """Whether the state is 'unavailable'."""

    value: StateValueT = Field(..., validation_alias=AliasChoices("state", "value"))
    """The state value, e.g. 'on', 'off', 23.5, etc."""

    attributes: AttributesBase = Field(...)
    """The attributes of the state."""

    @property
    def is_group(self) -> bool:
        """Whether this entity is a group entity (i.e. has multiple entity_ids)."""
        ids = self.attributes.entity_id
        return ids is not None and len(ids) > 1

    @property
    def time_since_last_change(self) -> TimeDelta | None:
        """Elapsed time since the state value last changed, or ``None`` if the timestamp is absent."""
        return elapsed_since(self.last_changed)

    @property
    def time_since_last_update(self) -> TimeDelta | None:
        """Elapsed time since the state or attributes last changed, or ``None`` if the timestamp is absent."""
        return elapsed_since(self.last_updated)

    @property
    def time_since_last_report(self) -> TimeDelta | None:
        """Elapsed time since the state was last reported, or ``None`` if the timestamp is absent."""
        return elapsed_since(self.last_reported)

    @property
    def extras(self) -> dict[str, Any]:
        """Extra fields not covered by the typed state model."""
        return self.model_extra or {}

    def extra(self, key: str, default: Any = None) -> Any:
        """Get a single extra field with a default."""
        return self.extras.get(key, default)

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        # Not `__init_subclass__`: that runs before pydantic builds `model_fields`, which `get_domain` reads.
        super().__pydantic_init_subclass__(**kwargs)
        # A subclass without its own `domain: Literal[...]` annotation is a narrowed view of a parent's
        # domain and stays unregistered on purpose, so it can't replace the parent's converter
        # process-wide (see the `sensor_shapes.py` module docstring).
        with suppress(NoDomainAnnotationError):
            register_state_converter(cls, domain=cls.get_domain())

    @field_validator("last_changed", "last_reported", "last_updated", mode="before")
    @classmethod
    def _validate_datetime_fields(cls, value: Any) -> Any:
        if isinstance(value, int | float):
            return date_utils.convert_utc_timestamp_to_tz(value)
        if isinstance(value, str):
            # need to use OffsetDateTime since the value is +00:00, not Z or a timezone
            return date_utils.convert_datetime_str_to_tz(value)

        return value

    @model_validator(mode="before")
    @classmethod
    def _validate_domain_and_state(cls, values: Any) -> Any:
        if not isinstance(values, dict):
            return values

        return normalize_raw_state(values)

    @classmethod
    def get_domain(cls) -> str:
        """Return the domain string from this class's own ``domain: Literal[...]`` annotation.

        An inherited ``domain`` annotation is ignored, so a plain subclass of ``LightState`` has no domain
        of its own.

        Returns:
            The first ``Literal`` argument, e.g. ``"light"``.

        Raises:
            NoDomainAnnotationError: If the class doesn't declare ``domain`` itself, or its annotation
                isn't a ``Literal`` of a string.
        """
        # `get_annotations` only says whether this class declares `domain`; its value can be an unevaluated
        # string, so the type comes from the field pydantic resolved. A `ClassVar` domain has no field.
        field = cls.model_fields.get("domain") if "domain" in get_annotations(cls) else None
        args = get_args(field.annotation) if field else ()
        if not args or not isinstance(args[0], str):
            raise NoDomainAnnotationError(cls, accessor_hint=cls.accessor_hint)
        return args[0]


def elapsed_since(timestamp: ZonedDateTime | None) -> TimeDelta | None:
    """Return the time elapsed since `timestamp`, or `None` if it is absent."""
    if timestamp is None:
        return None
    return date_utils.now() - timestamp


def normalize_raw_state(values: dict[str, Any]) -> dict[str, Any]:
    """Return a normalized copy of a raw Home Assistant state dict.

    Sets `domain` from the `entity_id` prefix, and maps an `"unknown"` or `"unavailable"` state to
    `None` with `is_unknown` or `is_unavailable` set. Shared by `BaseState` validation and the state
    registry so both apply the same rules.

    Args:
        values: The raw state dict. Not modified.

    Returns:
        A new dict with the normalized fields.
    """
    prepared = dict(values)

    entity_id = prepared.get("entity_id")
    if entity_id:
        prepared["domain"] = str(entity_id).split(".", 1)[0]

    state = prepared.get("state")
    if state == "unknown":
        prepared["is_unknown"] = True
        prepared["state"] = None
    elif state == "unavailable":
        prepared["is_unavailable"] = True
        prepared["state"] = None

    return prepared


class StringBaseState(BaseState[StringStateValue]):
    """Base class for string states."""

    value_type: ClassVar[type[Any] | tuple[type[Any], ...]] = (str, type(None))


class DateTimeBaseState(BaseState[DateTimeStateValue]):
    """Base class for datetime states.

    Valid state values are ZonedDateTime or None.
    """

    value_type: ClassVar[type[Any] | tuple[type[Any], ...]] = (ZonedDateTime, type(None))


class TimeBaseState(BaseState[TimeStateValue]):
    """Base class for Time states.

    Valid state values are Time or None.
    """

    value_type: ClassVar[type[Any] | tuple[type[Any], ...]] = (Time, type(None))


class BoolBaseState(BaseState[BoolStateValue]):
    """Base class for boolean states.

    Valid state values are True, False, or None.

    Will convert string values "on" and "off" to boolean True and False.
    """

    value_type: ClassVar[type[Any] | tuple[type[Any], ...]] = (bool, type(None))


class NumericBaseState(BaseState[NumericStateValue]):
    """Base class for numeric states.

    Will convert string values to float, int, or Decimal.
    Valid state values are int, float, Decimal, or None.
    """

    value_type: ClassVar[type[Any] | tuple[type[Any], ...]] = (int, float, Decimal, type(None))
