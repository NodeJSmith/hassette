"""``EntityStore``: app-declared entities and their state, kept in ``hassette-state.db`` (spec 164).

The file holds one JSON document per app instance in its ``entities`` table: ``{"entities": [record, ...]}``, where a
record holds one declaration's fields plus its value (``encode_value``'s text) and attributes (a JSON object).
``PRAGMA user_version`` versions the whole file. Reads are lenient: unknown fields are ignored, so a new declaration
field needs no version bump, because the instance's next commit rewrites the document from app code.

The file is owned state, unlike ``hassette.db``'s observed data, so it is never deleted, moved or recreated. A file
that is corrupt or newer than this code is refused as a whole, and a document that doesn't parse refuses its own
instance. Either way the data stays in place and the affected instances fail to start, naming the file.

Every write runs on the store's own ``WriteQueue``, so a job that commits and then updates memory runs to completion
even if its caller is cancelled. The connection runs ``synchronous = FULL``: a value is durable once its commit
returns, so a switch value Home Assistant has already shown survives a power cut.
"""

import contextlib
import json
import sqlite3
import typing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiosqlite

from hassette.core.database.write_queue import WriteQueue
from hassette.exceptions import StoreRefusedError
from hassette.exceptions.storage import StoreKind
from hassette.integration.declarations import Declaration, EntityState, IntegrationPlatform, encode_value
from hassette.utils.aiosqlite_utils import (
    SQLITE_BUSY_TIMEOUT_MS,
    SQLITE_BUSY_TIMEOUT_SECONDS,
    check_file,
    close_connection_pair,
    connect_daemon,
    execute_pragma_waiting,
    is_corruption,
    read_only_uri,
    stop_connection_sync,
)

if typing.TYPE_CHECKING:
    from hassette.resources.base import Resource

STATE_DB_FILENAME = "hassette-state.db"
"""The entity state file's name; it lives in ``data_dir``."""

SUPPORTED_STATE_VERSION = 1
"""The ``PRAGMA user_version`` this code writes and the highest it reads; a file stamped higher is refused.

Bump it only when older code would misread or lose data in the new format, not for a new declaration field.
"""

ENTITIES_TABLE = "entities"
"""The one table; ``check_file`` looks it up. The SQL below names it literally."""

SCHEMA_DDL = (
    "CREATE TABLE IF NOT EXISTS entities ("
    "app_key TEXT NOT NULL, instance_name TEXT NOT NULL, doc TEXT NOT NULL, PRIMARY KEY (app_key, instance_name))"
)

STATE_PRAGMAS = (
    "PRAGMA journal_mode = WAL",
    f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}",
    "PRAGMA synchronous = FULL",
)
"""The connection's pragmas, in order. Its own set, not the app store's ``WRITE_PRAGMAS``, which sets ``NORMAL``.

``FULL`` fsyncs the WAL on every commit, so a committed value survives a power cut. A value is committed before it is
published to Home Assistant (spec 157 D10), and under ``NORMAL`` a power cut could roll back a switch value Home
Assistant has already shown. ``journal_mode`` rewrites the file header, so these run only after the open check.
"""

UPSERT_SQL = (
    "INSERT INTO entities (app_key, instance_name, doc) VALUES (?, ?, ?) "
    "ON CONFLICT (app_key, instance_name) DO UPDATE SET doc = excluded.doc"
)

DELETE_SQL = "DELETE FROM entities WHERE app_key = ? AND instance_name = ?"

SELECT_ALL_SQL = "SELECT app_key, instance_name, doc FROM entities ORDER BY app_key, instance_name"

OPTIONAL_TEXT_FIELDS = ("default_entity_id", "entity_category", "icon", "unit", "device_class", "state_class")
"""Declaration fields a record stores as a string or ``null``."""

STORE_KIND: StoreKind = "entity_state"
"""How a refusal of this file names its store."""

InstanceKey: typing.TypeAlias = tuple[str, str]
"""``(app_key, instance_name)``."""


@dataclass(frozen=True, slots=True)
class StoredRow:
    """One stored entity as loaded: its declaration, and its value and attributes as stored."""

    app_key: str
    instance_name: str
    declaration: Declaration
    value_text: str | None
    """``encode_value``'s text for the value, or ``None``."""
    attributes: object
    """The stored attributes, a JSON object when the record is intact; anything else restores the default state."""


class EntityStore:
    """Owns ``hassette-state.db``: its connection, its write queue, and whether it, or any instance in it, is refused.

    ``IntegrationService`` creates it, calls ``open()`` at startup, runs each write job through ``submit()``, and
    ``close()``s it at shutdown. The write methods run inside a job and raise ``StoreRefusedError`` for a refused file
    or instance.
    """

    owner: "Resource"
    """The resource the store logs through, and whose shutdown deadline bounds the drain."""

    path: Path

    write_queue: WriteQueue
    """Serializes every write to this file, apart from ``hassette.db``'s queue."""

    conn: aiosqlite.Connection | None
    """The one connection, open from a successful ``open()`` until ``close()``. ``None`` for a refused file."""

    refusal: StoreRefusedError | None
    """Why the whole file was refused, or ``None``."""

    refused_instances: set[InstanceKey]
    """Instances whose stored document doesn't parse. Their documents are kept, and their writes refused."""

    CONN_ATTRS = ("conn",)

    def __init__(self, owner: "Resource", path: Path) -> None:
        self.owner = owner
        self.path = path
        self.write_queue = WriteQueue(owner, "EntityStore")
        self.conn = None
        self.refusal = None
        self.refused_instances = set()

    async def open(self) -> list[StoredRow]:
        """Open the file, check it, and load every stored entity; a missing file is created empty.

        A file that is corrupt or newer than ``SUPPORTED_STATE_VERSION`` is refused: one ERROR line, nothing loaded,
        and every later write raises ``StoreRefusedError``. A corruption code during the startup load refuses the
        file the same way. Any other failure (permissions, I/O, a full disk) propagates, with the connection closed.

        Returns:
            Every stored entity that parses, from every document, configured instance or not.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        created = not self.path.exists()
        try:
            rows = await self.connect_and_load()
        except Exception as exc:
            # A broken connection failing to close isn't actionable, and raising it would replace the error that
            # explains why the open failed; close_connection_pair() logs it itself.
            with contextlib.suppress(Exception):
                await close_connection_pair(self, self.CONN_ATTRS, self.owner.logger)
            refusal = self.classify_open_error(exc)
            if refusal is None:
                raise
            self.refuse(refusal, exc)
            rows = []
        self.write_queue.start(self.owner.hassette.config.database.write_queue_max)
        if self.refusal is None:
            instances = {(row.app_key, row.instance_name) for row in rows}
            self.owner.logger.info(
                "%s entity state database %s: loaded %d entities of %d app instances",
                "Created" if created else "Opened",
                self.path,
                len(rows),
                len(instances),
                extra={
                    "path": str(self.path),
                    "file_created": created,
                    "entities": len(rows),
                    "instances": len(instances),
                },
            )
        return rows

    def classify_open_error(self, exc: Exception) -> StoreRefusedError | None:
        """The refusal ``exc`` means, or ``None`` when it is an ordinary failure that should propagate."""
        if isinstance(exc, StoreRefusedError):
            return exc
        if isinstance(exc, sqlite3.Error) and is_corruption(exc):
            return StoreRefusedError(self.path, "corrupt", store=STORE_KIND)
        return None

    def refuse(self, refusal: StoreRefusedError, cause: Exception) -> None:
        """Record the whole file as refused, and log the one ERROR that says so.

        The SQLite error behind a ``corrupt`` refusal is logged as the traceback; a ``too_new`` refusal is its own
        cause and has none.
        """
        self.refusal = refusal
        self.owner.logger.error(
            "%s\n  Every app instance that declares entities fails to start until this is fixed.",
            refusal,
            exc_info=None if cause is refusal else cause,
            extra={"path": str(self.path), "reason": refusal.reason},
        )

    async def connect_and_load(self) -> list[StoredRow]:
        """Check the file and read every document read-only, then open the writable connection and set the file up.

        The check and the read run on their own read-only connection, closed before the writable one opens, so a
        refused file and its ``-wal`` are left exactly as they were (SQLite may add a ``-shm``, its rebuildable WAL
        index). A writable connection would change it even without a write: SQLite
        checkpoints a WAL file's pending frames into the main file when the last writable connection closes.

        Raises:
            StoreRefusedError: The file is newer than this code.
            sqlite3.Error: SQLite failed; ``open()`` classifies it.
        """
        # A missing file starts empty. read_only_uri() raises rather than creating one, so a file deleted after this
        # check fails the open instead of loading as empty; Hassette never deletes it.
        documents = await self.read_documents() if self.path.exists() else []
        self.conn = await connect_daemon(self.path, isolation_level=None, timeout=SQLITE_BUSY_TIMEOUT_SECONDS)
        for pragma in STATE_PRAGMAS:
            await execute_pragma_waiting(self.conn, pragma)
        await self.conn.execute(SCHEMA_DDL)
        await self.conn.execute(f"PRAGMA user_version = {SUPPORTED_STATE_VERSION}")
        rows: list[StoredRow] = []
        for app_key, instance_name, doc in documents:
            rows.extend(self.parse_document((app_key, instance_name), doc))
        return rows

    async def read_documents(self) -> list[Any]:
        """Check the existing file and read every stored document, on a read-only connection closed before returning.

        Raises:
            StoreRefusedError: The file is newer than this code.
            sqlite3.Error: A read failed.
        """
        conn = await connect_daemon(
            read_only_uri(self.path), uri=True, isolation_level=None, timeout=SQLITE_BUSY_TIMEOUT_SECONDS
        )
        try:
            has_table = await check_file(
                conn, self.path, table=ENTITIES_TABLE, supported_version=SUPPORTED_STATE_VERSION, store=STORE_KIND
            )
            if not has_table:
                return []
            async with conn.execute(SELECT_ALL_SQL) as cursor:
                return list(await cursor.fetchall())
        finally:
            await conn.close()

    def parse_document(self, instance: InstanceKey, doc: object) -> list[StoredRow]:
        """Parse one instance's document into its stored entities.

        A document that isn't a JSON object with an ``entities`` list refuses its instance, with an ERROR, and loads
        nothing for it. A record inside it that doesn't parse is skipped with a WARNING: the instance's next commit
        rewrites it as a new entity in its default state.
        """
        try:
            parsed = json.loads(doc) if isinstance(doc, str) else None
        except (ValueError, RecursionError):
            # The two ways decoding a string fails: malformed JSON, or nesting deeper than the recursion limit.
            parsed = None
        records = parsed.get("entities") if isinstance(parsed, dict) else None
        if not isinstance(records, list):
            self.refused_instances.add(instance)
            refusal = StoreRefusedError(self.path, "corrupt", store=STORE_KIND, instance=instance)
            self.owner.logger.error(
                "%s\n  Its document isn't a JSON object with an 'entities' list. It stays in the file, and the instance"
                " fails to start until the document is fixed or deleted.",
                refusal,
                extra={"app_key": instance[0], "instance_name": instance[1], "path": str(self.path)},
            )
            return []
        rows: list[StoredRow] = []
        for record in records:
            try:
                rows.append(decode_record(instance, record))
            except ValueError:
                fields = record if isinstance(record, dict) else {}
                key, platform = fields.get("key"), fields.get("platform")
                self.owner.logger.warning(
                    "Skipped stored %s '%s' of app instance '%s/%s': it doesn't parse",
                    platform,
                    key,
                    *instance,
                    extra={"app_key": instance[0], "instance_name": instance[1], "key": key},
                )
        return rows

    async def write_instance(self, instance: InstanceKey, entities: list[tuple[Declaration, EntityState]]) -> None:
        """Replace an instance's stored document with ``entities``; an empty set deletes the document. Runs in a job.

        Raises:
            StoreRefusedError: The file, or this instance's stored document, is refused.
        """
        if self.refusal is not None:
            # A fresh error per write, not the stored one: re-raising one instance would chain every caller's
            # traceback onto it.
            raise StoreRefusedError(
                self.path,
                self.refusal.reason,
                store=STORE_KIND,
                found=self.refusal.found,
                supported=self.refusal.supported,
            )
        if instance in self.refused_instances:
            raise StoreRefusedError(self.path, "corrupt", store=STORE_KIND, instance=instance)
        if self.conn is None:
            raise RuntimeError(f"EntityStore.write_instance() called for {instance} with the store closed")
        if not entities:
            await self.conn.execute(DELETE_SQL, instance)
            return
        await self.conn.execute(UPSERT_SQL, (*instance, encode_document(entities)))

    async def close(self, drain_timeout: float) -> None:
        """Drain queued writes (bounded by ``drain_timeout``), stop the worker, and close the connection.

        Safe to call again: a closed store has nothing left to close.
        """
        try:
            await self.write_queue.close(drain_timeout)
        finally:
            await close_connection_pair(self, self.CONN_ATTRS, self.owner.logger)

    def force_close(self) -> None:
        """Synchronously stop the worker and the connection, for force-terminal paths that can't await."""
        self.write_queue.force_close()
        stop_connection_sync(self.conn)
        self.conn = None


def encode_document(entities: list[tuple[Declaration, EntityState]]) -> str:
    """One instance's stored document: ``{"entities": [record, ...]}`` as JSON text."""
    return json.dumps({"entities": [encode_record(declaration, state) for declaration, state in entities]})


def encode_record(declaration: Declaration, state: EntityState) -> dict[str, object]:
    """One entity's stored record: its declaration's fields, and its value and attributes unless it is a button."""
    is_button = declaration.platform is IntegrationPlatform.BUTTON
    return {
        "key": declaration.key,
        "platform": str(declaration.platform),
        "name": declaration.name,
        "default_entity_id": declaration.default_entity_id,
        "entity_category": declaration.entity_category,
        "icon": declaration.icon,
        "initial": declaration.initial,
        "unit": declaration.unit,
        "device_class": declaration.device_class,
        "state_class": declaration.state_class,
        "options": None if declaration.options is None else list(declaration.options),
        "value": None if is_button else encode_value(state.value),
        "attributes": None if is_button else dict(state.attributes),
    }


def decode_record(instance: InstanceKey, record: object) -> StoredRow:
    """Build a ``StoredRow`` from a stored record, ignoring fields it doesn't know.

    Raises:
        ValueError: The record isn't an object, or its platform, a field's type or its options don't parse.
    """
    if not isinstance(record, dict):
        raise ValueError(f"stored record {record!r} isn't a JSON object")
    key, name = record.get("key"), record.get("name")
    if not isinstance(key, str) or not isinstance(name, str):
        raise ValueError(f"stored record {record!r} has no string key and name")
    for field in OPTIONAL_TEXT_FIELDS:
        value = record.get(field)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"stored {field} of {key!r} isn't a string")
    initial = record.get("initial")
    if initial is not None and not isinstance(initial, bool):
        raise ValueError(f"stored initial {initial!r} of {key!r} isn't a bool")
    value_text = record.get("value")
    if value_text is not None and not isinstance(value_text, str):
        raise ValueError(f"stored value {value_text!r} of {key!r} isn't encoded text")
    options = record.get("options")
    declaration = Declaration(
        key=key,
        platform=IntegrationPlatform(record.get("platform")),
        name=name,
        default_entity_id=record.get("default_entity_id"),
        entity_category=record.get("entity_category"),
        icon=record.get("icon"),
        initial=initial,
        unit=record.get("unit"),
        device_class=record.get("device_class"),
        state_class=record.get("state_class"),
        options=None if options is None else parse_options(options),
    )
    return StoredRow(instance[0], instance[1], declaration, value_text, record.get("attributes"))


def parse_options(options: object) -> tuple[str, ...]:
    """Decode a stored enum sensor's options.

    Raises:
        ValueError: The options aren't a list of strings.
    """
    if not isinstance(options, list) or not all(isinstance(option, str) for option in options):
        raise ValueError(f"stored options {options!r} aren't a list of strings")
    return tuple(options)
