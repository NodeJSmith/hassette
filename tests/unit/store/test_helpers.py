"""Unit tests for hassette.store._helpers free functions."""

import dataclasses
import enum
import math

import pytest
from pydantic import BaseModel, TypeAdapter
from whenever import ZonedDateTime

from hassette.store._helpers import ADAPTER_CACHE_SIZE, adapter_for, deserialize, resolve_ttl, serialize, validate_key


def test_resolve_ttl_uses_per_call_ttl_when_given() -> None:
    """A non-None per-call ttl wins over the instance default."""
    assert resolve_ttl(30, 60) == 30


def test_resolve_ttl_falls_back_to_default_when_ttl_none() -> None:
    """ttl=None falls back to the instance default_ttl."""
    assert resolve_ttl(None, 60) == 60


def test_resolve_ttl_returns_none_when_both_none() -> None:
    """When both ttl and default_ttl are None, the value persists indefinitely."""
    assert resolve_ttl(None, None) is None


def test_resolve_ttl_passes_through_zero() -> None:
    """ttl=0 is passed through unchanged -- callers special-case deletion."""
    assert resolve_ttl(0, 60) == 0


class Mode(enum.Enum):
    AWAY = "away"


@dataclasses.dataclass(frozen=True)
class Snapshot:
    brightness: int
    color: tuple[int, int, int]
    people: frozenset[str]


class Base(BaseModel):
    x: int


class Sub(Base):
    y: int


class Holder(BaseModel):
    item: Base


class NoSchema:
    """A plain class pydantic has no schema for."""


def test_plain_json_round_trips() -> None:
    blob = serialize({"a": 1, "b": [1, 2.5, "s", True, None]}, "k")
    assert deserialize(blob, "k") == {"a": 1, "b": [1, 2.5, "s", True, None]}


def test_stored_none_round_trips() -> None:
    assert deserialize(serialize(None, "k"), "k") is None


@pytest.mark.parametrize(
    ("value", "stored"),
    [
        pytest.param({1, 2}, [1, 2], id="set"),
        pytest.param((1.5, 2.5), [1.5, 2.5], id="tuple"),
        pytest.param(Mode.AWAY, "away", id="enum"),
        pytest.param({1: "x"}, {"1": "x"}, id="non-str-dict-key"),
        pytest.param(
            Snapshot(200, (255, 0, 0), frozenset({"ann"})),
            {"brightness": 200, "color": [255, 0, 0], "people": ["ann"]},
            id="dataclass",
        ),
    ],
)
def test_rich_values_are_stored_as_their_json_form(value: object, stored: object) -> None:
    """Reads return the JSON form, whatever type was written."""
    assert deserialize(serialize(value, "k"), "k") == stored


def test_json_form_rebuilds_with_type_adapter() -> None:
    """The documented rebuild path: TypeAdapter(T).validate_python on what a read returns."""
    original = {"when": ZonedDateTime(2026, 1, 1, 7, tz="America/Chicago"), "snap": Snapshot(1, (1, 2, 3), frozenset())}
    raw = deserialize(serialize(original, "k"), "k")
    assert TypeAdapter(ZonedDateTime).validate_python(raw["when"]) == original["when"]
    assert TypeAdapter(Snapshot).validate_python(raw["snap"]) == original["snap"]


def test_subclass_in_a_base_annotated_field_keeps_its_extra_fields() -> None:
    raw = deserialize(serialize(Holder(item=Sub(x=1, y=2)), "k"), "k")
    assert raw == {"item": {"x": 1, "y": 2}}


def test_nan_and_infinity_are_stored_and_read_back() -> None:
    raw = deserialize(serialize([math.nan, math.inf, -math.inf], "k"), "k")
    assert math.isnan(raw[0])
    assert raw[1:] == [math.inf, -math.inf]


def test_a_value_pydantic_cant_serialize_raises_type_error_naming_key_and_type() -> None:
    with pytest.raises(TypeError, match=r"key 'k'.*NoSchema"):
        serialize({"nested": NoSchema()}, "k")


def test_bytes_that_arent_json_raise_value_error_naming_the_key() -> None:
    with pytest.raises(ValueError, match="'k'"):
        deserialize(b"\x80\x04not json", "k")


def test_validate_key_accepts_non_empty_string() -> None:
    """A non-empty string key passes validation without raising."""
    validate_key("valid-key")


def test_validate_key_rejects_empty_string() -> None:
    """An empty string key raises ValueError."""
    with pytest.raises(ValueError, match="non-empty string"):
        validate_key("")


def test_validate_key_rejects_non_string() -> None:
    """A non-string key raises ValueError."""
    with pytest.raises(ValueError, match="non-empty string"):
        validate_key(123)  # pyright: ignore[reportArgumentType]


def test_adapter_cache_is_bounded() -> None:
    """The adapter cache is bounded so hot-reloaded classes aren't pinned for the process's life."""
    assert adapter_for.cache_info().maxsize == ADAPTER_CACHE_SIZE


def test_dict_keys_that_stringify_alike_keep_the_last_value() -> None:
    """Distinct keys with the same string form collapse on the way through JSON; the last one wins, with no error."""
    assert deserialize(serialize({1: "a", "1": "b"}, "k"), "k") == {"1": "b"}
