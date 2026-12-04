"""Typed reads: ``get(key, type=...)`` and ``get_or_set(..., type=...)`` rebuild the stored type."""

import dataclasses
import enum
import sqlite3
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Literal

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError
from whenever import Instant

from hassette.store._helpers import TABLE
from hassette.store.sync import SyncStore
from hassette.store.wrapper import AsyncStore

TAKEN_AT = Instant.from_utc(2026, 12, 4, 8, 30)
TTL_SECONDS = 60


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


def write_raw_row(db_path: Path, key: str, blob: bytes, expires_at: float | None = None) -> None:
    """Write a row's bytes directly, bypassing the store's own serialization."""
    conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        conn.execute(f"INSERT OR REPLACE INTO {TABLE} VALUES (?, ?, ?)", (key, blob, expires_at))
    finally:
        conn.close()


def write_expired_row(db_path: Path, key: str, blob: bytes) -> None:
    """Write a row that expired ten seconds ago."""
    write_raw_row(db_path, key, blob, expires_at=time.time() - 10)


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


@pytest.mark.parametrize(
    ("value", "value_type"),
    [
        pytest.param(TAKEN_AT, Instant | None, id="optional_present"),
        pytest.param(None, Instant | None, id="optional_null"),
        pytest.param("a", Literal["a", "b"], id="literal"),
        pytest.param(None, None, id="none"),
    ],
)
async def test_typed_get_accepts_non_class_type_forms(store: AsyncStore, value: Any, value_type: Any) -> None:
    await store.set("key", value)

    assert await store.get("key", default="missing", type=value_type) == value


async def test_type_none_is_a_typed_read_not_an_untyped_one(store: AsyncStore) -> None:
    await store.set("key", 5)

    with pytest.raises(ValidationError):
        await store.get("key", type=None)


async def test_stored_null_raises_when_type_does_not_admit_none(store: AsyncStore) -> None:
    await store.set("count", None)

    with pytest.raises(ValidationError):
        await store.get("count", default=0, type=int)

    assert await store.get("missing", type=int) is None


async def test_expired_row_that_would_not_fit_type_is_a_miss_and_deleted(store: AsyncStore) -> None:
    write_expired_row(store.db_path, "people", b'"carol"')

    assert await store.get("people", default="fallback", type=set[Person]) == "fallback"
    assert await store.get("people", default="gone") == "gone"


def test_sync_expired_row_that_would_not_fit_type_is_a_miss_and_deleted(sync_store: SyncStore) -> None:
    write_expired_row(sync_store.db_path, "people", b'"carol"')

    assert sync_store.get("people", default="fallback", type=set[Person]) == "fallback"
    assert sync_store.get("people", default="gone") == "gone"


async def test_creator_result_that_does_not_fit_type_raises_and_stores_nothing(store: AsyncStore) -> None:
    async def bad_creator() -> Any:
        return ["carol"]

    async def fixed_creator() -> set[Person]:
        return {Person.ANN}

    with pytest.raises(ValidationError) as exc_info:
        await store.get_or_set("people", bad_creator, type=set[Person])

    assert any("creator result for store key 'people'" in note for note in exc_info.value.__notes__)
    assert await store.get("people", default="nothing stored") == "nothing stored"
    assert await store.get_or_set("people", fixed_creator, type=set[Person]) == {Person.ANN}


def test_sync_creator_result_that_does_not_fit_type_raises_and_stores_nothing(sync_store: SyncStore) -> None:
    with pytest.raises(ValidationError) as exc_info:
        sync_store.get_or_set("people", lambda: ["carol"], type=set[Person])

    assert any("nothing was stored" in note for note in exc_info.value.__notes__)
    assert sync_store.get("people", default="nothing stored") == "nothing stored"


async def test_present_row_that_does_not_fit_type_raises_without_calling_creator(store: AsyncStore) -> None:
    """A stale row is kept and raises; deleting the key lets the creator rebuild it."""
    calls = 0

    async def creator() -> set[Person]:
        nonlocal calls
        calls += 1
        return {Person.BOB}

    await store.set("people", ["carol"])

    with pytest.raises(ValidationError) as exc_info:
        await store.get_or_set("people", creator, type=set[Person])

    assert calls == 0
    assert any("Stored value for key 'people'" in note for note in exc_info.value.__notes__)
    assert await store.get("people") == ["carol"]

    await store.delete("people")
    assert await store.get_or_set("people", creator, type=set[Person]) == {Person.BOB}
    assert calls == 1


def stored_expiry(db_path: Path, key: str) -> float | None:
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(f"SELECT expires_at FROM {TABLE} WHERE key = ?", (key,)).fetchone()[0]
    finally:
        conn.close()


async def test_typed_get_or_set_with_ttl_zero_raises_and_stores_nothing_when_the_result_does_not_fit(
    store: AsyncStore,
) -> None:
    async def bad_creator() -> Any:
        return ["carol"]

    write_expired_row(store.db_path, "people", b'"stale"')

    with pytest.raises(ValidationError):
        await store.get_or_set("people", bad_creator, ttl=0, type=set[Person])

    assert await store.get("people", default="gone") == "gone"


def test_sync_typed_get_or_set_with_ttl_zero_stores_nothing(sync_store: SyncStore) -> None:
    assert sync_store.get_or_set("people", lambda: {Person.BOB}, ttl=0, type=set[Person]) == {Person.BOB}
    assert sync_store.get("people", default="gone") == "gone"


async def test_typed_get_or_set_honours_a_default_ttl_of_zero(tmp_path: Path) -> None:
    instance = AsyncStore(tmp_path / "store.db", default_ttl=0)
    await instance.initialize()
    try:

        async def creator() -> set[Person]:
            return {Person.ANN}

        assert await instance.get_or_set("people", creator, type=set[Person]) == {Person.ANN}
        assert await instance.get("people", default="gone") == "gone"
    finally:
        await instance.close()


async def test_typed_get_or_set_stores_the_row_with_its_ttl(store: AsyncStore) -> None:
    async def creator() -> set[Person]:
        return {Person.ANN}

    before = time.time()
    await store.get_or_set("people", creator, ttl=TTL_SECONDS, type=set[Person])

    expiry = stored_expiry(store.db_path, "people")
    assert expiry is not None
    assert before + TTL_SECONDS <= expiry <= time.time() + TTL_SECONDS


def test_sync_typed_get_or_set_stores_the_row_with_its_ttl(sync_store: SyncStore) -> None:
    before = time.time()
    sync_store.get_or_set("people", lambda: {Person.ANN}, ttl=TTL_SECONDS, type=set[Person])

    expiry = stored_expiry(sync_store.db_path, "people")
    assert expiry is not None
    assert before + TTL_SECONDS <= expiry <= time.time() + TTL_SECONDS


async def test_typed_read_of_a_non_json_row_raises_json_invalid_and_keeps_the_row(store: AsyncStore) -> None:
    calls = 0

    async def creator() -> set[Person]:
        nonlocal calls
        calls += 1
        return {Person.ANN}

    write_raw_row(store.db_path, "people", b"{not json")

    with pytest.raises(ValidationError) as exc_info:
        await store.get("people", type=set[Person])
    assert exc_info.value.errors()[0]["type"] == "json_invalid"
    assert any("'people'" in note for note in exc_info.value.__notes__)

    with pytest.raises(ValidationError):
        await store.get_or_set("people", creator, type=set[Person])
    assert calls == 0

    with pytest.raises(ValueError, match="not valid JSON"):
        await store.get("people")


def test_sync_typed_read_of_a_non_json_row_raises_json_invalid_and_keeps_the_row(sync_store: SyncStore) -> None:
    write_raw_row(sync_store.db_path, "people", b"{not json")

    with pytest.raises(ValidationError) as exc_info:
        sync_store.get_or_set("people", lambda: {Person.ANN}, type=set[Person])

    assert exc_info.value.errors()[0]["type"] == "json_invalid"
    with pytest.raises(ValueError, match="not valid JSON"):
        sync_store.get("people")
