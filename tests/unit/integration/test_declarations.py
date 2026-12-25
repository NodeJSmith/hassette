"""Declaration and value rules for app-declared entities (spec 157 D5, D6, D12; spec 162 D1-D3)."""

from enum import IntEnum, StrEnum
from types import MappingProxyType

import pytest
from whenever import Date, Instant, OffsetDateTime, PlainDateTime, ZonedDateTime, hours

from hassette.integration.declarations import (
    UNAVAILABLE_STATE,
    Declaration,
    EntityState,
    EntityValue,
    IntegrationPlatform,
    check_attributes,
    check_restored,
    check_value,
    decode_value,
    default_state,
    encode_value,
    fits,
    resolve_state,
    validate_binary_sensor_device_class,
    validate_default_entity_id,
    validate_entity_category,
    validate_icon,
    validate_key,
    validate_name,
    validate_sensor_fields,
)

SWITCH = Declaration(key="show", platform=IntegrationPlatform.SWITCH, name="Show", initial=True)
BUTTON = Declaration(key="feed", platform=IntegrationPlatform.BUTTON, name="Feed")
NUMERIC = Declaration(key="temp", platform=IntegrationPlatform.SENSOR, name="T", device_class="temperature", unit="°C")
ENUM = Declaration(key="mode", platform=IntegrationPlatform.SENSOR, name="M", device_class="enum", options=("a", "b"))
TIMESTAMP = Declaration(key="next", platform=IntegrationPlatform.SENSOR, name="N", device_class="timestamp")
DATE = Declaration(key="day", platform=IntegrationPlatform.SENSOR, name="D", device_class="date")
STRING = Declaration(key="note", platform=IntegrationPlatform.SENSOR, name="Note")
HOME = Declaration(key="car_home", platform=IntegrationPlatform.BINARY_SENSOR, name="Car", device_class="presence")


@pytest.mark.parametrize("key", ["Feed", "1feed", "feed_", "feed-cat", "", 5])
def test_invalid_key_raises(key: object) -> None:
    with pytest.raises(ValueError, match="key"):
        validate_key(key, IntegrationPlatform.BUTTON)


def test_valid_key_passes() -> None:
    assert validate_key("feed_cat2", IntegrationPlatform.BUTTON) == "feed_cat2"


@pytest.mark.parametrize("name", [None, 5, ""])
def test_invalid_name_raises(name: object) -> None:
    with pytest.raises(ValueError, match="name must be a non-empty string"):
        validate_name(name, IntegrationPlatform.BUTTON)


def test_valid_name_passes() -> None:
    assert validate_name("Feed cat", IntegrationPlatform.BUTTON) == "Feed cat"


@pytest.mark.parametrize(
    "eid",
    [
        "switch.show",
        "button",
        "button.Feed",
        "button.feed-cat",
        "button.",
        "button._feed",
        "button.feed_",
        "button.feed\n",
    ],
)
def test_invalid_default_entity_id_raises(eid: str) -> None:
    with pytest.raises(ValueError, match="default_entity_id"):
        validate_default_entity_id(eid, IntegrationPlatform.BUTTON)


def test_non_string_default_entity_id_raises_value_error() -> None:
    with pytest.raises(ValueError, match="default_entity_id must be a string"):
        validate_default_entity_id(123, IntegrationPlatform.BUTTON)


def test_default_entity_id_on_matching_platform_passes() -> None:
    assert validate_default_entity_id("button.feed_cat", IntegrationPlatform.BUTTON) == "button.feed_cat"
    assert validate_default_entity_id(None, IntegrationPlatform.BUTTON) is None


@pytest.mark.parametrize("category", ["config", "diagnostic", None])
def test_valid_entity_category_passes(category: str | None) -> None:
    assert validate_entity_category(category, IntegrationPlatform.SWITCH) == category


@pytest.mark.parametrize("category", ["system", "Config", "", 1, [], {}])
def test_invalid_entity_category_raises(category: object) -> None:
    with pytest.raises(ValueError, match="entity_category must be one of 'config', 'diagnostic' or None"):
        validate_entity_category(category, IntegrationPlatform.SWITCH)


@pytest.mark.parametrize("icon", ["mdi:cat", "mdi:battery-50", "hass:home", None])
def test_valid_icon_passes(icon: str | None) -> None:
    assert validate_icon(icon, IntegrationPlatform.SENSOR) == icon


@pytest.mark.parametrize("icon", ["cat", "mdi:", ":cat", "mdi:cat food", "", 1, []])
def test_invalid_icon_raises(icon: object) -> None:
    with pytest.raises(ValueError, match="icon must be 'prefix:name'"):
        validate_icon(icon, IntegrationPlatform.SENSOR)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"device_class": "not_a_class", "state_class": None, "unit": None, "options": None}, "unknown device_class"),
        ({"device_class": None, "state_class": "sometimes", "unit": None, "options": None}, "unknown state_class"),
        ({"device_class": "enum", "state_class": None, "unit": None, "options": None}, "needs options"),
        ({"device_class": "enum", "state_class": None, "unit": None, "options": []}, "needs options"),
        ({"device_class": "enum", "state_class": None, "unit": None, "options": "auto"}, "needs options"),
        ({"device_class": "enum", "state_class": None, "unit": None, "options": ["a", "a"]}, "duplicate"),
        ({"device_class": None, "state_class": None, "unit": None, "options": "auto"}, "must be a list of strings"),
        ({"device_class": "temperature", "state_class": None, "unit": None, "options": ["a"]}, "only an enum sensor"),
        ({"device_class": "enum", "state_class": "measurement", "unit": None, "options": ["a"]}, "state_class or unit"),
        ({"device_class": "enum", "state_class": None, "unit": "g", "options": ["a"]}, "state_class or unit"),
    ],
)
def test_invalid_sensor_fields_raise(kwargs: dict, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        validate_sensor_fields("s", **kwargs)


def test_enum_options_become_a_tuple() -> None:
    assert validate_sensor_fields("s", device_class="enum", state_class=None, unit=None, options=["a", "b"]) == (
        "a",
        "b",
    )


@pytest.mark.parametrize(
    ("declaration", "value"),
    [
        (SWITCH, 1),
        (SWITCH, "on"),
        (NUMERIC, True),
        (NUMERIC, "5"),
        (NUMERIC, float("nan")),
        (NUMERIC, float("inf")),
        pytest.param(NUMERIC, 10**255, id="numeric-int-256-characters"),
        pytest.param(NUMERIC, -(10**254), id="numeric-int-256-characters-with-sign"),
        pytest.param(NUMERIC, 10**400, id="numeric-int-past-float-range"),
        pytest.param(NUMERIC, 10**5000, id="numeric-int-far-past-the-limit"),
        (ENUM, "c"),
        (TIMESTAMP, "2026-01-01T00:00:00Z"),
        (DATE, Instant.now()),
        (STRING, 5),
        (HOME, 1),
        (HOME, "on"),
    ],
)
def test_check_value_rejects_values_the_declaration_rejects(declaration: Declaration, value: object) -> None:
    with pytest.raises(ValueError, match=declaration.key):
        check_value(declaration, value)


def test_button_has_no_state() -> None:
    with pytest.raises(ValueError, match="no state"):
        check_value(BUTTON, None)


@pytest.mark.parametrize(
    "value",
    [10**254, 10**255 - 1, -(10**254 - 1)],
    ids=["255-digits", "255-nines", "255-characters-with-sign"],
)
def test_check_value_accepts_ints_up_to_the_state_length(value: int) -> None:
    assert check_value(NUMERIC, value) == value


def test_fits_is_false_for_an_int_past_the_state_length() -> None:
    assert fits(NUMERIC, 10**255 - 1)
    assert not fits(NUMERIC, 10**255)


def test_check_value_accepts_and_normalizes() -> None:
    now = Instant.now()
    assert check_value(SWITCH, False) is False
    assert check_value(SWITCH, None) is None
    assert check_value(NUMERIC, 5) == 5
    assert check_value(NUMERIC, 2.5) == 2.5
    assert check_value(ENUM, "b") == "b"
    assert check_value(DATE, Date(2026, 1, 2)) == Date(2026, 1, 2)
    assert check_value(STRING, "hello") == "hello"
    assert check_value(HOME, True) is True
    assert check_value(HOME, False) is False
    assert check_value(HOME, None) is None
    assert check_value(NUMERIC, None) is None
    assert check_value(TIMESTAMP, now) == now
    assert check_value(TIMESTAMP, now.to_tz("Europe/Paris")) == now
    assert isinstance(check_value(TIMESTAMP, ZonedDateTime(2026, 1, 1, tz="UTC")), Instant)
    offset = OffsetDateTime(2026, 1, 1, offset=hours(2))
    assert check_value(TIMESTAMP, offset) == offset.to_instant()


def test_fits_reports_whether_a_restored_value_still_fits() -> None:
    assert fits(NUMERIC, 21.5)
    assert not fits(ENUM, 21.5)
    assert fits(ENUM, None)
    assert fits(SWITCH, None)
    assert not fits(SWITCH, 1)
    assert fits(HOME, None)
    assert not fits(HOME, 1)


@pytest.mark.parametrize(
    ("declaration", "value"),
    [
        (SWITCH, True),
        (SWITCH, None),
        (NUMERIC, 21.5),
        (NUMERIC, 3),
        (ENUM, "a"),
        (TIMESTAMP, Instant.from_utc(2026, 1, 1, 12)),
        (DATE, Date(2026, 1, 2)),
        (STRING, "x"),
        (STRING, None),
        (HOME, False),
        (HOME, None),
    ],
)
def test_values_round_trip_through_the_value_column(declaration: Declaration, value: object) -> None:
    assert decode_value(declaration, encode_value(value)) == value  # pyright: ignore[reportArgumentType]


def test_timestamp_is_stored_as_iso_8601_with_offset() -> None:
    assert encode_value(Instant.from_utc(2026, 1, 1, 12)) == '"2026-01-01T12:00:00Z"'
    assert encode_value(Date(2026, 1, 2)) == '"2026-01-02"'


def test_decode_value_raises_on_unparseable_text() -> None:
    with pytest.raises(ValueError, match="invalid ISO 8601"):
        decode_value(TIMESTAMP, '"not a time"')


def test_check_attributes() -> None:
    assert check_attributes("k", None) == {}
    assert check_attributes("k", {"x": 1}) == {"x": 1}
    assert check_attributes("k", MappingProxyType({"x": 1})) == {"x": 1}
    with pytest.raises(ValueError, match="JSON"):
        check_attributes("k", {"x": object()})
    with pytest.raises(ValueError, match="string keys"):
        check_attributes("k", {1: "x"})  # pyright: ignore[reportArgumentType]


def test_default_state() -> None:
    assert default_state(SWITCH).value is True
    assert (
        default_state(Declaration(key="s", platform=IntegrationPlatform.SWITCH, name="S", initial=False)).value is False
    )
    assert default_state(Declaration(key="s", platform=IntegrationPlatform.SWITCH, name="S")).value is None
    assert default_state(NUMERIC).value is None
    assert default_state(HOME).value is None


@pytest.mark.parametrize("device_class", [None, "presence", "door"])
def test_valid_binary_sensor_device_class_passes(device_class: str | None) -> None:
    assert validate_binary_sensor_device_class("b", device_class) == device_class


@pytest.mark.parametrize("device_class", ["temperature", "Door", 5])
def test_invalid_binary_sensor_device_class_raises(device_class: object) -> None:
    with pytest.raises(ValueError, match="unknown device_class"):
        validate_binary_sensor_device_class("b", device_class)


def test_binary_sensor_default_entity_id_uses_its_platform() -> None:
    platform = IntegrationPlatform.BINARY_SENSOR
    assert validate_default_entity_id("binary_sensor.car_home", platform) == "binary_sensor.car_home"
    with pytest.raises(ValueError, match=r"'binary_sensor\.<object_id>'"):
        validate_default_entity_id("sensor.car_home", platform)


def test_unknown_and_unavailable_are_exclusive() -> None:
    assert EntityState().is_unknown
    assert not EntityState().is_unavailable
    assert UNAVAILABLE_STATE.is_unavailable
    assert not UNAVAILABLE_STATE.is_unknown
    assert UNAVAILABLE_STATE.value is None
    assert UNAVAILABLE_STATE.attributes == {}
    assert not EntityState(value=False).is_unknown


def test_set_none_differs_from_unavailable() -> None:
    """The service's no-op check compares states, so a ``set(None)`` after ``set_unavailable()`` must write."""
    assert EntityState() != UNAVAILABLE_STATE


def test_resolve_state_keeps_a_restored_unavailable_state() -> None:
    """Spec 162 D2: a restored unavailable state is kept as given; only the DB restore (a restart) drops the mark."""
    state, reset = resolve_state(SWITCH, pending=None, restored=UNAVAILABLE_STATE)
    assert state == UNAVAILABLE_STATE
    assert not reset


def test_resolve_state_keeps_a_pending_unavailable_mark() -> None:
    state, _ = resolve_state(NUMERIC, UNAVAILABLE_STATE, EntityState(value=3))
    assert state is UNAVAILABLE_STATE


@pytest.mark.parametrize("value", [None, True, 5, 2.5, "away", Date(2026, 1, 2), Instant.from_utc(2026, 1, 1)])
def test_check_restored_wraps_a_bare_value(value: EntityValue) -> None:
    assert check_restored("visits", value) == EntityState(value)


def test_check_restored_gives_the_plain_type_of_an_enum_member() -> None:
    """As a restart does: the value was stored as JSON."""

    class Mode(StrEnum):
        AWAY = "away"

    class Level(IntEnum):
        HIGH = 3

    mode, level = check_restored("mode", Mode.AWAY), check_restored("level", EntityState(Level.HIGH))
    assert (mode.value, type(mode.value)) == ("away", str)
    assert (level.value, type(level.value)) == (3, int)


@pytest.mark.parametrize(
    "value", [ZonedDateTime(2026, 1, 1, 8, tz="Europe/Paris"), OffsetDateTime(2026, 1, 1, 8, offset=hours(1))]
)
def test_check_restored_turns_an_aware_time_into_an_instant(value: ZonedDateTime | OffsetDateTime) -> None:
    state = EntityState(value)  # pyright: ignore[reportArgumentType]
    for restored in (check_restored("last_visit", value), check_restored("last_visit", state)):
        assert isinstance(restored.value, Instant)
        assert restored.value == Instant.from_utc(2026, 1, 1, 7)


def test_check_restored_copies_attributes_as_json() -> None:
    attributes = {"rooms": ["hall"]}
    restored = check_restored("visits", EntityState(3, attributes))
    attributes["rooms"].append("den")
    assert restored == EntityState(3, {"rooms": ["hall"]})


def test_check_restored_drops_the_unavailable_mark() -> None:
    assert check_restored("visits", UNAVAILABLE_STATE) == EntityState()


@pytest.mark.parametrize(
    "value",
    [
        pytest.param([1], id="list"),
        pytest.param(object(), id="object"),
        pytest.param(PlainDateTime(2026, 1, 1), id="naive-datetime"),
        pytest.param(float("inf"), id="infinite"),
        pytest.param(10**255, id="int-too-long"),
        pytest.param(EntityState([1]), id="list-in-a-state"),  # pyright: ignore[reportArgumentType]
        pytest.param(EntityState(EntityState(3)), id="nested-state"),  # pyright: ignore[reportArgumentType]
    ],
)
def test_check_restored_rejects_what_no_entity_can_hold(value: object) -> None:
    with pytest.raises(ValueError, match="visits"):
        check_restored("visits", value)


@pytest.mark.parametrize("key", ["light.kitchen", "Visits", "", 5])
def test_check_restored_rejects_an_invalid_key(key: object) -> None:
    with pytest.raises(ValueError, match="restored entity key"):
        check_restored(key, 3)
