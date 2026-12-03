"""Pyright probe pinning how store reads are typed.

A ``str``/``int``/``float``/``bool`` default or creator result narrows the read to that type. Any other default
or creator type (container, model, set, datetime, ``None``), and a read with no default, is ``JsonValue``, so a
container read type-checks only after a cast or a ``TypeAdapter``/``model_validate`` rebuild.
"""

# ruff: noqa
# pyright: basic

import enum
from typing import assert_type

from pydantic import JsonValue

from hassette.store import AsyncStore, SyncStore


class Mode(enum.StrEnum):
    AWAY = "away"


async def str_creator() -> str:
    return "x"


async def list_creator() -> list[int]:
    return [1]


async def probe_async(store: AsyncStore) -> None:
    assert_type(await store.get("key", default=0), int)
    assert_type(await store.get("key", default="s"), str)
    assert_type(await store.get("key", default=1.5), float)
    assert_type(await store.get("key", default=True), bool)
    assert_type(await store.get("key", default=Mode.AWAY), Mode)
    assert_type(await store.get("key", default=[]), JsonValue)
    assert_type(await store.get("key", default={}), JsonValue)
    assert_type(await store.get("key", default=None), JsonValue)
    assert_type(await store.get("key"), JsonValue)
    assert_type(await store.get_or_set("key", str_creator), str)
    assert_type(await store.get_or_set("key", list_creator), JsonValue)
    rich: list[int] = await store.get("key", default=[])  # pyright: ignore[reportAssignmentType]


def probe_sync(store: SyncStore) -> None:
    assert_type(store.get("key", default=0), int)
    assert_type(store.get("key", default=Mode.AWAY), Mode)
    assert_type(store.get("key", default=[]), JsonValue)
    assert_type(store.get("key"), JsonValue)
    assert_type(store.get_or_set("key", lambda: "x"), str)
    assert_type(store.get_or_set("key", lambda: [1]), JsonValue)
