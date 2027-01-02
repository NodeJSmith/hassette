"""What an app instance declares through ``self.integration``, and the rules its values follow.

A declaration describes one entity: its key, platform and display fields. Its state is a value plus attributes.
Values follow Home Assistant's rules (spec 157 D5): a sensor's shape, from ``classify_sensor_shape``, decides which
Python types its ``set()`` accepts; a switch or binary sensor takes a ``bool`` or ``None``.
"""

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any, TypeAlias, get_args

from whenever import Date, Instant, OffsetDateTime, ZonedDateTime

from hassette.config.classes import instance_name_reason
from hassette.const.sensor import DEVICE_CLASS, STATE_CLASS
from hassette.models.states.binary_sensor import BinarySensorDeviceClass
from hassette.models.states.sensor_shapes import SensorShape, classify_sensor_shape
from hassette.utils.hass_utils import VALID_ENTITY_ID

KNOWN_DEVICE_CLASSES: frozenset[str] = frozenset(get_args(DEVICE_CLASS))
KNOWN_STATE_CLASSES: frozenset[str] = frozenset(get_args(STATE_CLASS))
KNOWN_BINARY_SENSOR_DEVICE_CLASSES: frozenset[str] = frozenset(BinarySensorDeviceClass)
ICON_PATTERN = re.compile(r"[^\s:]+:\S+")
"""A Home Assistant icon name, ``prefix:name`` such as ``mdi:cat``. Loose on purpose, like Home Assistant's own check:
the prefix names an icon set, and Hassette can't know which sets the frontend has installed."""
ENTITY_CATEGORIES: frozenset[str] = frozenset({"config", "diagnostic"})
"""Home Assistant's entity categories: ``config`` for a control that changes the device's setup or maintains it,
``diagnostic`` for a reading or control that only helps diagnose it."""

HA_MAX_STATE_LENGTH = 255
"""Home Assistant's limit on a state string's length (``MAX_LENGTH_STATE_STATE``)."""
MAX_NUMERIC_INT = 10**HA_MAX_STATE_LENGTH - 1
"""The largest int a numeric sensor takes: the most that prints in ``HA_MAX_STATE_LENGTH`` characters. Compared by
value because ``str()`` on a huge int can raise, depending on the interpreter's int-to-str digit limit."""
MIN_NUMERIC_INT = -(10 ** (HA_MAX_STATE_LENGTH - 1) - 1)
"""The smallest int a numeric sensor takes; one digit fewer than the maximum, to leave room for the minus sign."""

AWARE_TYPES = (Instant, ZonedDateTime, OffsetDateTime)
"""The ``whenever`` types a timestamp sensor accepts; each is normalized to an ``Instant``."""

EntityValue: TypeAlias = bool | int | float | str | Instant | Date | None  # noqa: UP040 - public: a plain union at runtime
"""A switch's, sensor's or binary sensor's value as a handle exposes it. ``None`` is unknown, or unavailable when the
state's ``is_unavailable`` is set."""


class IntegrationPlatform(StrEnum):
    """The Home Assistant platform a declaration creates an entity on."""

    BUTTON = "button"
    SWITCH = "switch"
    SENSOR = "sensor"
    BINARY_SENSOR = "binary_sensor"


class CommandDispatchResult(StrEnum):
    """What ``IntegrationService.dispatch_command`` did with a press or toggle."""

    DISPATCHED = "dispatched"
    """The command event was published. Not proof the handler ran: its execution mode may drop it."""

    NOT_RUNNING = "not_running"
    """The instance has no live ``Integration`` owner (it hasn't committed yet, or has stopped), so nothing was
    published."""

    NOT_DECLARED = "not_declared"
    """The instance's committed declarations have no such key on that platform, so nothing was published."""


@dataclass(frozen=True, slots=True)
class Declaration:
    """One declared entity: everything that describes it, without its state.

    ``initial`` is set for a switch only, as its starting value (``None`` starts it unknown). ``add_switch``
    passes its own default, ``False``; the field's ``None`` default is for the other platforms. ``unit``,
    ``state_class`` and ``options`` are set for a sensor only, and ``device_class`` for a sensor or binary
    sensor. ``entity_category`` and ``icon`` apply to every platform.
    """

    key: str
    platform: IntegrationPlatform
    name: str
    default_entity_id: str | None = None
    entity_category: str | None = None
    icon: str | None = None
    initial: bool | None = None
    unit: str | None = None
    device_class: str | None = None
    state_class: str | None = None
    options: tuple[str, ...] | None = None

    @property
    def shape(self) -> SensorShape:
        """A sensor's value shape; ``UNKNOWN`` (a string sensor) for one with no basis for another.

        Meaningful for a sensor only: a binary sensor's ``device_class`` is from a different set.
        """
        return classify_sensor_shape(
            {"device_class": self.device_class, "state_class": self.state_class, "unit_of_measurement": self.unit}
        )


@dataclass(frozen=True, slots=True)
class EntityState:
    """A stateful entity's state, replaced whole by ``set()`` (spec 157 D13) or ``set_unavailable()``.

    ``set()`` gives a value and attributes, ``set_unavailable()`` the fixed ``UNAVAILABLE_STATE``. The flag is never
    stored: a restart restores an unavailable entity as unknown, while an instance reload keeps the mark.
    """

    value: EntityValue = None
    attributes: Mapping[str, Any] = field(default_factory=dict)
    is_unavailable: bool = False
    """Whether the app marked the entity unavailable in this run; ``value`` is then ``None`` and ``attributes``
    empty."""

    @property
    def is_unknown(self) -> bool:
        """Whether the entity has no value and isn't unavailable."""
        return self.value is None and not self.is_unavailable


UNAVAILABLE_STATE = EntityState(attributes=MappingProxyType({}), is_unavailable=True)
"""The state ``set_unavailable()`` writes: no value, no attributes. The next ``set()`` replaces it."""


@dataclass(frozen=True, slots=True)
class CommittedEntity:
    """A committed declaration and its current state."""

    declaration: Declaration
    state: EntityState


def default_state(declaration: Declaration) -> EntityState:
    """The state of an entity with nothing stored: a switch's ``initial``, else unknown."""
    if declaration.platform is IntegrationPlatform.SWITCH:
        return EntityState(value=declaration.initial)
    return EntityState()


def resolve_state(
    declaration: Declaration, pending: EntityState | None, restored: EntityState | None
) -> tuple[EntityState, bool]:
    """The state an entity starts its run with, and whether a restored value was reset (spec 157 D12).

    Its pending ``set()`` or ``set_unavailable()`` state, else its restored state if the declaration accepts it,
    else its default. The one home of that precedence: the handle reads it during initialization, and the commit
    applies it. On an instance reload the restored state is the one in memory, so an unavailable mark carries over;
    after a restart it comes from the database, which never stores the mark (spec 162 D2).
    """
    if declaration.platform is IntegrationPlatform.BUTTON:
        return EntityState(), False
    if pending is not None:
        return pending, False
    if restored is None:
        return default_state(declaration), False
    if fits(declaration, restored.value):
        return restored, False
    return default_state(declaration), True


def validate_key(key: object, label: str) -> str:
    """Return ``key`` if it follows the ``instance_name`` rule, else raise ``ValueError``.

    ``label`` says whose key it is in the error, such as the entity's platform.
    """
    if not isinstance(key, str):
        raise ValueError(f"{label} key must be a string, got {key!r}")
    if reason := instance_name_reason(key):
        raise ValueError(f"{label} key {key!r} {reason}")
    return key


def validate_name(name: object, platform: IntegrationPlatform) -> str:
    """Return ``name`` if it is a non-empty string, else raise ``ValueError``."""
    if not isinstance(name, str) or not name:
        raise ValueError(f"{platform} name must be a non-empty string, got {name!r}")
    return name


def validate_default_entity_id(default_entity_id: object, platform: IntegrationPlatform) -> str | None:
    """Return ``default_entity_id`` if it is ``None`` or a valid entity id on ``platform``; else raise ``ValueError``.

    A valid one is ``<platform>.<object_id>``, with an object id of lowercase letters, digits and ``_``.
    """
    if default_entity_id is None:
        return None
    if not isinstance(default_entity_id, str):
        raise ValueError(f"default_entity_id must be a string, got {default_entity_id!r}")
    domain, _, _ = default_entity_id.partition(".")
    if domain != platform or not VALID_ENTITY_ID.fullmatch(default_entity_id):
        raise ValueError(
            f"default_entity_id {default_entity_id!r} must be '{platform}.<object_id>', where the object id uses "
            "only lowercase letters, digits and '_', and doesn't start or end with '_'"
        )
    return default_entity_id


def validate_entity_category(entity_category: object, platform: IntegrationPlatform) -> str | None:
    """Return ``entity_category`` if it is ``None``, ``"config"`` or ``"diagnostic"``; else raise ``ValueError``."""
    if entity_category is None or (isinstance(entity_category, str) and entity_category in ENTITY_CATEGORIES):
        return entity_category
    valid = ", ".join(repr(category) for category in sorted(ENTITY_CATEGORIES))
    raise ValueError(f"{platform} entity_category must be one of {valid} or None, got {entity_category!r}")


def validate_icon(icon: object, platform: IntegrationPlatform) -> str | None:
    """Return ``icon`` if it is ``None`` or an icon name of the form ``prefix:name``; else raise ``ValueError``."""
    if icon is None or (isinstance(icon, str) and ICON_PATTERN.fullmatch(icon)):
        return icon
    raise ValueError(f"{platform} icon must be 'prefix:name' (such as 'mdi:cat') or None, got {icon!r}")


def base_declaration(
    key: str,
    platform: IntegrationPlatform,
    *,
    name: object,
    default_entity_id: object,
    entity_category: object,
    icon: object,
) -> Declaration:
    """A declaration with the fields every platform shares, each validated; ``replace()`` adds a platform's own.

    Raises:
        ValueError: An invalid name, ``default_entity_id``, ``entity_category`` or ``icon``.
    """
    return Declaration(
        key=key,
        platform=platform,
        name=validate_name(name, platform),
        default_entity_id=validate_default_entity_id(default_entity_id, platform),
        entity_category=validate_entity_category(entity_category, platform),
        icon=validate_icon(icon, platform),
    )


def validate_sensor_fields(
    key: str,
    *,
    device_class: str | None,
    state_class: str | None,
    unit: str | None,
    options: list[str] | tuple[str, ...] | None,
) -> tuple[str, ...] | None:
    """Check a sensor declaration's fields the way Home Assistant does; return ``options`` as a tuple.

    Raises:
        ValueError: An unknown device or state class, an enum sensor without options or with a state class or
            unit (Home Assistant rejects both), or options on a sensor that isn't an enum sensor.
    """
    if device_class is not None and device_class not in KNOWN_DEVICE_CLASSES:
        raise ValueError(f"sensor {key!r} has unknown device_class {device_class!r}")
    if state_class is not None and state_class not in KNOWN_STATE_CLASSES:
        valid = ", ".join(sorted(KNOWN_STATE_CLASSES))
        raise ValueError(f"sensor {key!r} has unknown state_class {state_class!r}; use one of {valid}")
    if device_class == "enum":
        if state_class is not None or unit is not None:
            raise ValueError(f"enum sensor {key!r} can't have a state_class or unit; Home Assistant rejects both")
        if (
            not isinstance(options, list | tuple)
            or not options
            or not all(isinstance(option, str) for option in options)
        ):
            raise ValueError(f"enum sensor {key!r} needs options, a non-empty list of strings")
        if len(set(options)) != len(options):
            raise ValueError(f"enum sensor {key!r} has duplicate options")
        return tuple(options)
    if options is not None:
        if not isinstance(options, list | tuple):
            raise ValueError(f"sensor {key!r} options must be a list of strings, got {options!r}")
        raise ValueError(f"sensor {key!r} has options, which only an enum sensor (device_class='enum') takes")
    return None


def validate_binary_sensor_device_class(key: str, device_class: object) -> str | None:
    """Return ``device_class`` if it is ``None`` or one of Home Assistant's binary sensor device classes.

    Raises:
        ValueError: Any other value.
    """
    if device_class is None or (isinstance(device_class, str) and device_class in KNOWN_BINARY_SENSOR_DEVICE_CLASSES):
        return device_class
    raise ValueError(f"binary sensor {key!r} has unknown device_class {device_class!r}")


def check_value(declaration: Declaration, value: object) -> EntityValue:
    """Return ``value`` as the declaration stores it, or raise ``ValueError`` if the declaration rejects it.

    A switch or binary sensor takes a ``bool`` or ``None`` (unknown). A sensor takes ``None``
    (unknown) or a value of its shape: a number (never a ``bool``) for a numeric sensor, one of its options for an
    enum sensor, an aware ``whenever`` type for a timestamp sensor (normalized to ``Instant``), a ``whenever.Date``
    for a date sensor, and a string otherwise.
    """
    key = declaration.key
    if declaration.platform is IntegrationPlatform.BUTTON:
        raise ValueError(f"button {key!r} has no state")
    if declaration.platform in (IntegrationPlatform.SWITCH, IntegrationPlatform.BINARY_SENSOR):
        if value is not None and not isinstance(value, bool):
            label = str(declaration.platform).replace("_", " ")
            raise ValueError(f"{label} {key!r} takes a bool or None, got {value!r}")
        return value
    if value is None:
        return None
    shape = declaration.shape
    if shape is SensorShape.NUMERIC:
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"numeric sensor {key!r} takes an int or float, got {value!r}")
        return check_number(key, value)
    if shape is SensorShape.ENUM:
        if not isinstance(value, str) or value not in (declaration.options or ()):
            raise ValueError(f"enum sensor {key!r} takes one of {list(declaration.options or ())}, got {value!r}")
        return value
    if shape is SensorShape.TIMESTAMP:
        if not isinstance(value, AWARE_TYPES):
            raise ValueError(
                f"timestamp sensor {key!r} takes a whenever Instant, ZonedDateTime or OffsetDateTime, got {value!r}"
            )
        return as_instant(value)
    if shape is SensorShape.DATE:
        if not isinstance(value, Date):
            raise ValueError(f"date sensor {key!r} takes a whenever Date, got {value!r}")
        return value
    if not isinstance(value, str):
        raise ValueError(
            f"sensor {key!r} takes a string (it has no numeric, enum, timestamp or date shape), got {value!r}"
        )
    return value


def as_instant(value: Instant | ZonedDateTime | OffsetDateTime) -> Instant:
    """Return the ``Instant`` a timestamp sensor stores for ``value``, one of ``AWARE_TYPES``."""
    return value if isinstance(value, Instant) else value.to_instant()


def check_number(key: str, value: int | float) -> int | float:
    """Return ``value`` if a numeric sensor can hold it, or raise ``ValueError`` if it isn't finite or is too long."""
    # Every int is finite, and math.isfinite raises OverflowError on an int beyond float range.
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"numeric sensor {key!r} takes a finite number, got {value!r}")
    if isinstance(value, int) and not MIN_NUMERIC_INT <= value <= MAX_NUMERIC_INT:
        raise ValueError(
            f"numeric sensor {key!r} takes an int of at most {HA_MAX_STATE_LENGTH} characters "
            f"(Home Assistant's state length limit, sign included), got one of {value.bit_length()} bits"
        )
    return value


def check_restored(key: object, restored: object) -> EntityState:
    """Return the state a restart would restore for ``key``, from what a test says the last run left.

    ``restored`` is a value or an ``EntityState``. No declaration exists yet, so this rejects only what no entity could
    have saved; ``resolve_state`` later checks the value against the entity the app declares. The result has the form
    a restart gives: an aware ``whenever`` time as an ``Instant``, attributes as JSON data, and a state marked
    unavailable as unknown, since the mark is never stored.

    Raises:
        ValueError: ``key`` isn't a valid entity key, or no entity could hold the value or attributes.
    """
    try:
        key = validate_key(key, "restored entity")
    except ValueError as exc:
        raise ValueError(
            f"{exc}. Use the key the app declares the entity with, not a Home Assistant entity ID"
        ) from None
    if not isinstance(restored, EntityState):
        return EntityState(value=check_restored_value(key, restored))
    if restored.is_unavailable:
        return EntityState()
    return EntityState(
        value=check_restored_value(key, restored.value), attributes=check_attributes(key, restored.attributes)
    )


def check_restored_value(key: str, value: object) -> EntityValue:
    """Return ``value`` as some entity would hold it, or raise ``ValueError`` if none could; see ``check_restored``."""
    if isinstance(value, AWARE_TYPES):
        return as_instant(value)
    if value is None or isinstance(value, bool | Date):
        return value
    if isinstance(value, int | float | str):
        if not isinstance(value, str):
            check_number(key, value)
        # A subclass such as a StrEnum member is stored as JSON, so a restart gives back the plain type.
        return json.loads(json.dumps(value))
    raise ValueError(
        f"no entity can hold {value!r}, given as the restored value of {key!r}. Use a bool, int, float, str, None or a "
        "whenever Instant, ZonedDateTime, OffsetDateTime or Date; for attributes, use EntityState(value, attributes)"
    )


def fits(declaration: Declaration, value: EntityValue) -> bool:
    """Whether ``declaration`` accepts ``value`` unchanged, as a restored value must (spec 157 D12)."""
    try:
        return check_value(declaration, value) == value
    except ValueError:
        return False


def check_attributes(key: str, attributes: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return ``attributes`` as a deep copy in stored (JSON) form, or raise ``ValueError`` if it isn't a JSON object.

    The copy shares nothing with the caller, so mutating the caller's dict later can't change committed state.
    """
    if attributes is None:
        return {}
    if not isinstance(attributes, Mapping) or not all(isinstance(name, str) for name in attributes):
        raise ValueError(f"{key!r} attributes must be a mapping with string keys")
    try:
        encoded = json.dumps(dict(attributes), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key!r} attributes must be JSON-serializable: {exc}") from exc
    return json.loads(encoded)


def encode_value(value: EntityValue) -> str | None:
    """Encode a value for the value column: JSON, with a timestamp or date as its ISO 8601 string."""
    if value is None:
        return None
    if isinstance(value, Instant | Date):
        return json.dumps(value.format_iso())
    return json.dumps(value, allow_nan=False)


def decode_value(declaration: Declaration, text: str | None) -> EntityValue:
    """Decode a value column back to the type ``declaration`` gives its handle.

    Raises:
        ValueError: The stored text doesn't parse as the declaration's type.
    """
    if text is None:
        return None
    raw = json.loads(text)
    if declaration.platform is IntegrationPlatform.SENSOR and isinstance(raw, str):
        shape = declaration.shape
        if shape is SensorShape.TIMESTAMP:
            return Instant.parse_iso(raw)
        if shape is SensorShape.DATE:
            return Date.parse_iso(raw)
    if raw is not None and not isinstance(raw, bool | int | float | str):
        raise ValueError(f"stored value for {declaration.key!r} is not a JSON scalar: {text!r}")
    return raw
