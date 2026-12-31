"""Shared free functions and constants for the store package.

Constants and functions for :class:`~hassette.store.wrapper.AsyncStore` and
:class:`~hassette.store.sync.SyncStore`. Neither class inherits from a shared base --
async/sync makes direct inheritance awkward, so the SQL, pragmas, TTL and expiry, serialization, and
key validation live here for them to import directly.
"""

import functools
import logging
import time
from collections.abc import Sequence
from typing import Any, TypeVar

import pydantic_core
from pydantic import TypeAdapter, ValidationError

from hassette.utils.aiosqlite_utils import SQLITE_BUSY_TIMEOUT_MS, checkpoint_blocked

logger = logging.getLogger(__name__)

ScalarT = TypeVar("ScalarT", bound=str | int | float | bool)
"""The read types a store narrows to from a ``default`` or creator result; every other read is ``JsonValue``.

A scalar's JSON form is the scalar itself, so the narrowed type holds for anything but a ``StrEnum``/``IntEnum``
default, which reads back as its plain value. A container's contents can change shape through JSON, so containers
don't narrow. A read given ``type=`` is typed by that instead (``ValueT``).
"""

ValueT = TypeVar("ValueT")
"""The type a read given ``type=`` validates a present row into."""

DefaultT = TypeVar("DefaultT")
"""The type of a typed read's ``default``, returned as-is when the row is missing or expired."""

MISSING = object()
"""Sentinel for a missing or expired row, distinct from a stored ``None`` (JSON ``null``)."""

TABLE = "store_entries"
"""The table every store file keeps its rows in."""

SCHEMA_DDL = f"CREATE TABLE IF NOT EXISTS {TABLE} (key TEXT PRIMARY KEY, value BLOB NOT NULL, expires_at REAL)"
"""The DDL statement that creates the store table, run when a file doesn't have it yet."""

# The S608 suppressions below are safe: the only text interpolated into the SQL is the TABLE constant and, in
# delete_keys_sql(), a run of literal "?" placeholders. Keys and values are always bound as parameters.
SELECT_ENTRY_SQL = f"SELECT value, expires_at FROM {TABLE} WHERE key = ?"  # noqa: S608
"""Read one row. Parameters: key."""

UPSERT_ENTRY_SQL = (
    f"INSERT INTO {TABLE} (key, value, expires_at) VALUES (?, ?, ?) "  # noqa: S608
    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, expires_at = excluded.expires_at"
)
"""Insert or replace one row. Parameters: key, value, expires_at."""

DELETE_EXPIRED_SQL = (
    f"DELETE FROM {TABLE} "  # noqa: S608
    "WHERE key = ? AND CAST(value AS BLOB) = CAST(? AS BLOB) AND expires_at IS ?"
)
"""Delete a row only if it is still the one the reader saw. Parameters: key, value, expires_at.

The casts make the comparison byte-for-byte: both stores read an externally written TEXT value as bytes, and SQLite
never treats a BLOB as equal to TEXT.
"""

DELETE_KEY_SQL = f"DELETE FROM {TABLE} WHERE key = ?"  # noqa: S608
"""Delete one row. Parameters: key."""

DELETE_ALL_SQL = f"DELETE FROM {TABLE}"  # noqa: S608
"""Delete every row. No parameters."""

SUPPORTED_SCHEMA_VERSION = 1
"""Highest ``PRAGMA user_version`` this code reads; ``AsyncStore.initialize()`` refuses a file stamped higher.

Version 1 stores each value as JSON bytes. ``AsyncStore.initialize()`` stamps it on every file it creates.
"""

ADAPTER_CACHE_SIZE = 256
"""How many value types :func:`adapter_for` keeps a ``TypeAdapter`` for.

Bounded so a hot-reloaded app's old classes fall out of the cache instead of being pinned for the process's life.
"""

BUSY_TIMEOUT_PRAGMA = f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}"
"""How long a connection waits on another's lock before failing. Part of both pragma sets below."""

WRITE_PRAGMAS = (
    "PRAGMA journal_mode = WAL",
    BUSY_TIMEOUT_PRAGMA,
    "PRAGMA synchronous = NORMAL",
)
"""Pragmas every connection that writes a store file sets, in order.

``synchronous = NORMAL`` matches ``hassette.db``. It trades durability for fewer fsyncs, down from SQLite's default
``FULL``: in WAL mode it can't corrupt the file, but a power cut can roll back the last commits. ``journal_mode``
rewrites the file header, so ``AsyncStore`` runs these only after its open checks pass.
"""

READ_PRAGMAS = ("PRAGMA query_only = ON", BUSY_TIMEOUT_PRAGMA)
"""Pragmas ``AsyncStore``'s read connection sets, in order."""


def delete_keys_sql(count: int) -> str:
    """Return the statement that deletes every row matching one of *count* keys. Parameters: the keys."""
    placeholders = ",".join("?" for _ in range(count))
    return f"DELETE FROM {TABLE} WHERE key IN ({placeholders})"  # noqa: S608


def log_checkpoint_outcome(row: Sequence[Any] | None) -> None:
    """Warn if a ``CHECKPOINT_TRUNCATE_SQL`` result row says it was blocked.

    A blocked checkpoint (a reader held the WAL open past the busy timeout) doesn't raise. It is
    best-effort here -- the data is already cleared and a later auto-checkpoint returns the space --
    so it is logged, not raised.
    """
    if checkpoint_blocked(row):
        result = None if row is None else tuple(row)
        logger.warning("Store clear: WAL checkpoint did not complete (%s); disk space is returned later", result)


def resolve_ttl(ttl: int | None, default_ttl: int | None) -> int | None:
    """Resolve the effective TTL (seconds) for a ``set()`` call.

    Resolution order: per-call ``ttl`` -> instance ``default_ttl`` -> ``None`` (persist
    indefinitely). ``ttl=0`` is passed through unchanged -- callers special-case it as
    "delete any existing entry, don't store the new value".
    """
    if ttl is not None:
        return ttl
    return default_ttl


def compute_expires_at(ttl: int | None) -> float | None:
    """Return the Unix time a row stored now with *ttl* seconds expires at, or None if it never does."""
    return None if ttl is None else time.time() + ttl


def is_expired(expires_at: float | None) -> bool:
    """Whether a row's ``expires_at`` has passed. A row without one never expires."""
    return expires_at is not None and expires_at < time.time()


@functools.lru_cache(maxsize=ADAPTER_CACHE_SIZE)
def adapter_for(value_type: type) -> TypeAdapter[Any]:
    """Return a ``TypeAdapter`` for *value_type*, built once per type while it stays in the bounded cache."""
    return TypeAdapter(value_type)


def json_fallback(value: object) -> Any:
    """Dump a value ``pydantic_core.to_json`` has no built-in serializer for, through its type's pydantic schema.

    This is what lets the store take dataclasses, sets inside plain containers, ``whenever`` types and anything
    else pydantic can describe. A type pydantic can't build a schema for raises here, and ``to_json`` reports it as a
    ``PydanticSerializationError``.

    This dump doesn't pass ``serialize_as_any``: with it, pydantic can't serialize ``whenever`` types. So a model
    subclass held inside a type that only this fallback serializes (one with a hand-written core schema) is written
    with its base model's fields only.
    """
    return adapter_for(type(value)).dump_python(value, mode="json")


def serialize(value: object, key: str) -> bytes:
    """Encode *value* as the JSON bytes stored in the ``store_entries.value`` column.

    ``serialize_as_any`` keeps a subclass's extra fields when it sits in a field annotated with its base model. The
    one exception is a value only :func:`json_fallback` can serialize; its docstring says why.
    ``NaN`` and ``±inf`` are written as the ``NaN``/``Infinity`` tokens, which :func:`deserialize` reads back.

    Raises:
        TypeError: Pydantic can't serialize *value* (or something inside it); the message names *key* and the type.
    """
    try:
        return pydantic_core.to_json(value, fallback=json_fallback, serialize_as_any=True)
    except pydantic_core.PydanticSerializationError as exc:
        detail = str(exc).splitlines()[0]
        raise TypeError(f"Can't store a {type(value).__name__} under key {key!r}: {detail}") from exc


def deserialize(blob: bytes, key: str) -> Any:
    """Decode a stored row's JSON bytes into plain JSON data.

    The result is a ``dict``, ``list``, ``str``, ``int``, ``float``, ``bool`` or ``None``.

    Raises:
        ValueError: The bytes aren't JSON. ``serialize()`` always writes JSON, so only a corrupted or externally
            written row gets here. The row is left in place.
    """
    try:
        return pydantic_core.from_json(blob)
    except ValueError as exc:
        raise ValueError(f"Stored value for key {key!r} is not valid JSON and can't be read: {exc}") from exc


def decode(blob: bytes, key: str, value_type: Any) -> Any:
    """Decode a stored row's JSON bytes, rebuilt as *value_type* unless it is ``MISSING``.

    With ``value_type=MISSING`` (an untyped read) this is :func:`deserialize`. Otherwise the bytes are validated as
    JSON input against *value_type*, so a model, dataclass, set, tuple, enum or ``whenever`` type comes back as
    itself. ``None`` is a real type here: it validates as ``None``. Validating JSON input (not the decoded Python
    data) is what lets a ``strict=True`` model accept the strings and lists its JSON form holds.

    Raises:
        ValueError: Untyped, the bytes aren't JSON.
        pydantic.ValidationError: Typed, the row isn't JSON or doesn't fit *value_type*; a note on the error names
            *key*. The row is left in place either way.
    """
    if value_type is MISSING:
        return deserialize(blob, key)
    try:
        return adapter_for(value_type).validate_json(blob)
    except ValidationError as exc:
        exc.add_note(f"Stored value for key {key!r} can't be read as {value_type!r}; the row is kept.")
        raise


def read_back_created(value: object, key: str, value_type: Any) -> tuple[Any, bytes]:
    """Serialize a ``get_or_set`` creator's result and read it back the way a later read of *key* would.

    Returns the read-back value (validated as *value_type*, or the JSON form when it is ``MISSING``) and the bytes
    to store. Validation runs before the caller writes anything, so a result that doesn't fit *value_type* is never
    stored: the key stays a miss and a fixed creator recovers on the next call.

    Raises:
        TypeError: Pydantic can't serialize *value*.
        pydantic.ValidationError: *value* doesn't fit *value_type* once serialized; a note on the error names *key*.
    """
    blob = serialize(value, key)
    if value_type is MISSING:
        return deserialize(blob, key), blob
    try:
        return adapter_for(value_type).validate_json(blob), blob
    except ValidationError as exc:
        exc.add_note(f"creator result for store key {key!r} does not fit {value_type!r}; nothing was stored.")
        raise


def validate_key(key: str) -> None:
    """Validate a store key.

    Raises:
        ValueError: If *key* is not a non-empty string.
    """
    if not isinstance(key, str) or not key:
        raise ValueError(f"Store key must be a non-empty string, got {key!r}")
