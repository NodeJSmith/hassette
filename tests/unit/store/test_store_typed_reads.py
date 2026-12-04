"""Typed reads: ``get(key, type=...)`` and ``get_or_set(..., type=...)`` rebuild the stored type."""

import dataclasses
import enum
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError
from whenever import Instant

from hassette.store.sync import SyncStore
from hassette.store.wrapper import AsyncStore

TAKEN_AT = Instant.from_utc(2026, 12, 4, 8, 30)


class Person(enum.Enum):
    ANN = "ann"
    BOB = "bob"


@dataclasses.dataclass(frozen=True)
class LightSnapshot:
    brightness: int
    color: tuple[int, int, int]


class StrictReading(BaseModel):
    model_config = ConfigDict(strict=True)

    value: float
    taken_at: Instant
    range: tuple[int, int]


def round_trip_cases() -> list[Any]:
    """One stored value per rich type, with the ``type=`` that reads it back."""
    return [
        pytest.param(LightSnapshot(200, (255, 128, 0)), LightSnapshot, id="dataclass"),
        pytest.param({"kitchen": LightSnapshot(10, (1, 2, 3))}, dict[str, LightSnapshot], id="dict_of_dataclass"),
        pytest.param({Person.ANN, Person.BOB}, set[Person], id="set"),
        pytest.param((1, "x", 2.5), tuple[int, str, float], id="tuple"),
        pytest.param(TAKEN_AT, Instant, id="whenever"),
        pytest.param(Person.BOB, Person, id="enum"),
        pytest.param(StrictReading(value=1.5, taken_at=TAKEN_AT, range=(0, 10)), StrictReading, id="strict_model"),
    ]


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[AsyncStore]:
    instance = AsyncStore(tmp_path / "store.db")
    await instance.initialize()
    try:
        yield instance
    finally:
        await instance.close()


@pytest.fixture
def sync_store(store: AsyncStore) -> SyncStore:
    return store.sync


@pytest.mark.parametrize(("value", "value_type"), round_trip_cases())
async def test_typed_get_rebuilds_the_stored_type(store: AsyncStore, value: Any, value_type: Any) -> None:
    await store.set("key", value)

    assert await store.get("key", type=value_type) == value


@pytest.mark.parametrize(("value", "value_type"), round_trip_cases())
def test_sync_typed_get_rebuilds_the_stored_type(sync_store: SyncStore, value: Any, value_type: Any) -> None:
    sync_store.set("key", value)

    assert sync_store.get("key", type=value_type) == value


async def test_untyped_get_still_returns_json(store: AsyncStore) -> None:
    await store.set("people", {Person.ANN})

    assert await store.get("people") == ["ann"]


async def test_mismatched_row_raises_validation_error_and_is_kept(store: AsyncStore) -> None:
    await store.set("snapshot", {"brightness": "not a number"})

    with pytest.raises(ValidationError) as exc_info:
        await store.get("snapshot", default=None, type=LightSnapshot)

    assert isinstance(exc_info.value, ValueError)
    assert any("'snapshot'" in note for note in exc_info.value.__notes__)
    assert await store.get("snapshot") == {"brightness": "not a number"}


def test_sync_mismatched_row_raises_validation_error_and_is_kept(sync_store: SyncStore) -> None:
    sync_store.set("people", ["carol"])

    with pytest.raises(ValidationError):
        sync_store.get("people", type=set[Person])

    assert sync_store.get("people") == ["carol"]


async def test_typed_get_returns_default_unvalidated_on_miss(store: AsyncStore) -> None:
    sentinel = object()

    assert await store.get("missing", type=set[Person]) is None
    assert await store.get("missing", sentinel, type=set[Person]) is sentinel


async def test_typed_get_or_set_returns_the_typed_value_on_miss_and_hit(store: AsyncStore) -> None:
    reading = StrictReading(value=2.0, taken_at=TAKEN_AT, range=(1, 2))
    calls = 0

    async def creator() -> StrictReading:
        nonlocal calls
        calls += 1
        return reading

    assert await store.get_or_set("reading", creator, type=StrictReading) == reading
    assert await store.get_or_set("reading", creator, type=StrictReading) == reading
    assert calls == 1


async def test_typed_get_or_set_with_ttl_zero_still_returns_the_typed_value(store: AsyncStore) -> None:
    async def creator() -> set[Person]:
        return {Person.ANN}

    assert await store.get_or_set("people", creator, ttl=0, type=set[Person]) == {Person.ANN}
    assert await store.get("people") is None


def test_sync_typed_get_or_set_returns_the_typed_value(sync_store: SyncStore) -> None:
    created = sync_store.get_or_set("snap", lambda: LightSnapshot(5, (0, 0, 0)), type=LightSnapshot)

    assert created == LightSnapshot(5, (0, 0, 0))
    assert sync_store.get_or_set("snap", lambda: LightSnapshot(9, (9, 9, 9)), type=LightSnapshot) == created
