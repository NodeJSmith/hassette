"""``hassette-state.db``: its layout, durability level, and refusals (spec 164 D3, D4, D5, D7)."""

import asyncio
import json
import logging
import sqlite3
from pathlib import Path

import pytest

from hassette.core.database_service import DatabaseService
from hassette.core.integration_store import SCHEMA_DDL, SUPPORTED_STATE_VERSION, EntityStore
from hassette.exceptions import StoreRefusedError
from hassette.integration.declarations import Declaration, EntityState, IntegrationPlatform
from hassette.testing import wait_for
from tests.integration.database._fixtures_entity_state import (
    StateDb,
    db,
    make_integration,
    owner,
    start_service,
    stored_documents,
    write_document,
)
from tests.support.helpers import async_noop
from tests.support.sql import sqlite_conn

__all__ = ["db"]  # re-exposed as a fixture

GARBAGE = b"not a valid sqlite database" * 10

TEMP = Declaration(key="temp", platform=IntegrationPlatform.SENSOR, name="Temp", unit="°C")
SHOW = Declaration(key="show", platform=IntegrationPlatform.SWITCH, name="Show", initial=False)


def corruption_error() -> sqlite3.DatabaseError:
    """An error carrying SQLite's ``SQLITE_CORRUPT`` code, as a damaged page read raises."""
    exc = sqlite3.DatabaseError("database disk image is malformed")
    exc.sqlite_errorcode = sqlite3.SQLITE_CORRUPT  # pyright: ignore[reportAttributeAccessIssue]
    return exc


def error_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.levelno == logging.ERROR]


async def test_first_start_creates_the_file_at_version_one_and_logs_it(
    db: StateDb, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        await start_service(db)

    with sqlite_conn(db.path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SUPPORTED_STATE_VERSION
    [line] = [record for record in caplog.records if "entity state database" in record.getMessage()]
    assert line.getMessage() == f"Created entity state database {db.path}: loaded 0 entities of 0 app instances"


async def test_a_later_start_says_opened_and_counts_what_it_loaded(
    db: StateDb, caplog: pytest.LogCaptureFixture
) -> None:
    service = await start_service(db)
    await service.commit_instance(owner("kitchen"), [TEMP, SHOW], {})
    await service.commit_instance(owner("garage"), [TEMP], {})
    caplog.clear()

    with caplog.at_level(logging.INFO):
        await start_service(db)

    [line] = [record for record in caplog.records if "entity state database" in record.getMessage()]
    assert line.getMessage() == f"Opened entity state database {db.path}: loaded 3 entities of 2 app instances"


async def test_connection_runs_synchronous_full(db: StateDb) -> None:
    """Spec 164 D3: a commit is durable once it returns, unlike the cache's and hassette.db's NORMAL."""
    service = await start_service(db)
    conn = service.entity_store.conn
    assert conn is not None
    async with conn.execute("PRAGMA synchronous") as cursor:
        row = await cursor.fetchone()
    assert row is not None
    assert row[0] == 2  # FULL


async def test_one_document_per_instance_holds_every_record(db: StateDb) -> None:
    service = await start_service(db)
    await service.commit_instance(owner(), [TEMP, SHOW], {"temp": EntityState(21.5, {"a": 1})})

    [(instance, doc)] = stored_documents(db).items()
    assert instance == ("my_app", "kitchen")
    assert list(doc) == ["entities"]
    records = {record["key"]: record for record in doc["entities"]}
    assert records["temp"]["value"] == "21.5"
    assert records["temp"]["attributes"] == {"a": 1}
    assert records["temp"]["unit"] == "°C"
    assert records["show"]["initial"] is False


async def test_unknown_fields_in_a_record_are_ignored(db: StateDb) -> None:
    service = await start_service(db)
    await service.commit_instance(owner(), [TEMP], {"temp": EntityState(4, {})})
    doc = stored_documents(db)[("my_app", "kitchen")]
    doc["added_later"] = True
    doc["entities"][0]["field_from_a_newer_release"] = "x"
    write_document(db, "kitchen", json.dumps(doc))

    rebooted = await start_service(db)

    [entity] = rebooted.entities("my_app", "kitchen")
    assert (entity.declaration, entity.state) == (TEMP, EntityState(4, {}))


async def test_an_instance_whose_set_becomes_empty_has_its_document_deleted(db: StateDb) -> None:
    service = await start_service(db)
    await service.commit_instance(owner(), [TEMP], {})
    assert ("my_app", "kitchen") in stored_documents(db)

    await service.commit_instance(owner(), [], {})

    assert stored_documents(db) == {}


async def test_a_set_rewrites_the_whole_document_from_memory(db: StateDb) -> None:
    service = await start_service(db)
    live = owner()
    await service.commit_instance(live, [TEMP, SHOW], {"temp": EntityState(1, {}), "show": EntityState(True, {})})

    await service.set_state(live, TEMP, EntityState(2, {"b": 2}))

    records = {record["key"]: record for record in stored_documents(db)[("my_app", "kitchen")]["entities"]}
    assert (records["temp"]["value"], records["temp"]["attributes"]) == ("2", {"b": 2})
    assert records["show"]["value"] == "true"


@pytest.mark.parametrize("contents", ["garbage", "too_new"])
async def test_a_refused_file_starts_the_service_and_refuses_every_commit(
    db: StateDb, caplog: pytest.LogCaptureFixture, contents: str
) -> None:
    """Spec 164 D4: one ERROR, the service still marks ready, the file is untouched and each commit raises."""
    db.path.parent.mkdir(parents=True, exist_ok=True)
    if contents == "garbage":
        db.path.write_bytes(GARBAGE)
    else:
        with sqlite_conn(db.path) as conn:
            conn.execute("CREATE TABLE entities (app_key TEXT, instance_name TEXT, doc TEXT)")
            conn.execute(f"PRAGMA user_version = {SUPPORTED_STATE_VERSION + 1}")
            conn.commit()
    before = db.path.read_bytes()

    with caplog.at_level(logging.ERROR):
        service = await start_service(db)

    assert service.is_ready()
    [error] = error_records(caplog)
    assert str(db.path) in error.getMessage()
    with pytest.raises(StoreRefusedError) as exc_info:
        await service.commit_instance(owner(), [TEMP], {})
    refusal = exc_info.value
    assert (refusal.store, refusal.path, refusal.instance) == ("entity_state", db.path, None)
    assert f"Refused to open entity state database {db.path}" in str(refusal)
    assert "resets the value of every switch and sensor" in str(refusal)
    if contents == "too_new":
        assert (refusal.reason, refusal.found, refusal.supported) == (
            "too_new",
            SUPPORTED_STATE_VERSION + 1,
            SUPPORTED_STATE_VERSION,
        )
    else:
        assert refusal.reason == "corrupt"
    assert service.entities("my_app", "kitchen") == []
    await service.close_store()
    assert db.path.read_bytes() == before


async def test_an_instance_that_declares_nothing_still_starts_on_a_refused_file(db: StateDb) -> None:
    db.path.parent.mkdir(parents=True, exist_ok=True)
    db.path.write_bytes(GARBAGE)
    service = await start_service(db)

    integration = make_integration(service)

    assert await integration._commit_declarations() is None
    assert service.is_owner(integration)


async def test_a_corruption_code_during_the_load_refuses_the_file(
    db: StateDb, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fail_with_corruption(_store: EntityStore) -> None:
        raise corruption_error()

    monkeypatch.setattr(EntityStore, "connect_and_load", fail_with_corruption)
    with caplog.at_level(logging.ERROR):
        service = await start_service(db)

    assert len(error_records(caplog)) == 1
    with pytest.raises(StoreRefusedError) as exc_info:
        await service.commit_instance(owner(), [TEMP], {})
    assert exc_info.value.reason == "corrupt"


@pytest.mark.parametrize("doc", ["not json", "[]", '{"entities": {}}', '{"other": []}'])
async def test_a_document_that_does_not_parse_refuses_only_its_instance(
    db: StateDb, caplog: pytest.LogCaptureFixture, doc: str
) -> None:
    """Spec 164 D7: the instance is refused and its document kept; other instances load and commit."""
    service = await start_service(db)
    await service.commit_instance(owner("kitchen"), [TEMP], {"temp": EntityState(1, {})})
    await service.commit_instance(owner("garage"), [TEMP], {"temp": EntityState(2, {})})
    write_document(db, "kitchen", doc)

    with caplog.at_level(logging.ERROR):
        rebooted = await start_service(db)

    [error] = error_records(caplog)
    assert "'my_app/kitchen'" in error.getMessage()
    assert str(db.path) in error.getMessage()
    assert rebooted.entities("my_app", "kitchen") == []
    assert [entity.state.value for entity in rebooted.entities("my_app", "garage")] == [2]
    with pytest.raises(StoreRefusedError) as exc_info:
        await rebooted.commit_instance(owner("kitchen"), [TEMP], {})
    refusal = exc_info.value
    assert (refusal.reason, refusal.instance) == ("corrupt", ("my_app", "kitchen"))
    assert "app instance 'my_app/kitchen'" in str(refusal)
    await rebooted.commit_instance(owner("garage"), [TEMP], {})
    with sqlite_conn(db.path) as conn:
        [(kept,)] = conn.execute("SELECT doc FROM entities WHERE instance_name = 'kitchen'").fetchall()
    assert kept == doc


async def test_close_drains_queued_writes_and_is_safe_to_repeat(db: StateDb) -> None:
    service = await start_service(db)
    live = owner()
    await service.commit_instance(live, [TEMP], {})
    queue = service.entity_store.write_queue
    free = asyncio.Event()

    async def occupy_writer() -> None:
        await free.wait()

    blocker = asyncio.create_task(service.run_write(occupy_writer()))
    await wait_for(lambda: queue.executing_future is not None, desc="the writer is busy")
    pending = asyncio.create_task(service.set_state(live, TEMP, EntityState(9, {})))
    await wait_for(lambda: queue.queue is not None and queue.queue.qsize() > 0, desc="the set is queued")
    closing = asyncio.create_task(service.close_store())
    await wait_for(lambda: not queue.is_open, desc="the queue is detached")
    free.set()
    await closing
    await blocker
    await pending
    await service.close_store()

    assert service.entity_store.conn is None
    assert not service.entity_store.write_queue.is_open
    [record] = stored_documents(db)[("my_app", "kitchen")]["entities"]
    assert record["value"] == "9"


def write_file_damaged_past_its_first_row(path: Path) -> bytes:
    """A version-1 entity state file whose first document reads fine but whose second spills onto damaged pages.

    The table's root page (2) and its index (3) are intact, so the open check's one-row read succeeds. The second
    document is large enough to overflow onto pages 4 and up; each gets a next-page pointer past the end of the file,
    which the full load's read of that document reports as ``SQLITE_CORRUPT``.
    """
    with sqlite_conn(path) as conn:
        conn.execute(SCHEMA_DDL)
        conn.execute(f"PRAGMA user_version = {SUPPORTED_STATE_VERSION}")
        conn.execute("INSERT INTO entities VALUES ('my_app', 'a', ?)", (json.dumps({"entities": []}),))
        big = json.dumps({"entities": [], "pad": "x" * 20_000})
        conn.execute("INSERT INTO entities VALUES ('my_app', 'b', ?)", (big,))
        conn.commit()
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        page_count = conn.execute("PRAGMA page_count").fetchone()[0]
    data = bytearray(path.read_bytes())
    for page in range(4, page_count + 1):
        start = (page - 1) * page_size
        data[start : start + 4] = b"\xff\xff\xff\xff"
    path.write_bytes(bytes(data))
    return bytes(data)


async def test_a_file_damaged_past_its_first_row_is_refused_and_left_byte_for_byte(db: StateDb) -> None:
    """The full load runs before any write, so a refusal it raises leaves the header and journal mode untouched."""
    db.path.parent.mkdir(parents=True, exist_ok=True)
    before = write_file_damaged_past_its_first_row(db.path)

    service = await start_service(db)

    assert service.entity_store.refusal is not None
    assert service.entity_store.refusal.reason == "corrupt"
    await service.close_store()
    assert db.path.read_bytes() == before
    assert not db.path.with_name(f"{db.path.name}-wal").exists()


async def test_each_file_has_its_own_write_queue(
    db: StateDb, initialized_service: DatabaseService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec 164 D1: a wedged entity write never holds up a ``hassette.db`` write, and times out under its own name."""
    service = await start_service(db)
    queue = service.entity_store.write_queue
    assert queue is not initialized_service.write_queue
    started, free = asyncio.Event(), asyncio.Event()

    async def stuck_entity_write() -> None:
        started.set()
        await free.wait()

    blocker = asyncio.create_task(service.run_write(stuck_entity_write()))
    await asyncio.wait_for(started.wait(), timeout=1)
    try:
        async with asyncio.timeout(5):
            await initialized_service.submit(async_noop())
        monkeypatch.setattr(db.hassette.config.database, "write_submit_timeout_seconds", 0.2)
        with pytest.raises(TimeoutError, match="EntityStore write still queued"):
            await service.run_write(async_noop())
        assert not blocker.done()
    finally:
        free.set()
        await blocker
