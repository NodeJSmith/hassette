"""IntegrationService against a real ``hassette-state.db`` (spec 157 D4, D10, D12, D13; spec 164)."""

import asyncio
import json
import logging
from collections.abc import Coroutine
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
from hassette_wire import EntityStateChangedWsMessage
from pydantic import TypeAdapter

from hassette.core.integration_service import CommitCounts, IntegrationService
from hassette.core.integration_store import EntityStore
from hassette.integration import Integration, IntegrationSensor
from hassette.integration.declarations import (
    UNAVAILABLE_STATE,
    CommandDispatchResult,
    Declaration,
    EntityState,
    IntegrationPlatform,
)
from hassette.integration.errors import IntegrationDeclarationClosedError, IntegrationHandleClosedError
from hassette.schemas.ws_queue import WsQueueItem
from hassette.testing import wait_for
from tests.integration.database._fixtures_entity_state import (
    StateDb,
    db,
    make_integration,
    owner,
    start_service,
    stored_documents,
    stored_rows,
    write_document,
)
from tests.support.helpers import async_noop
from tests.support.web_mocks import create_mock_runtime_query_service

FEED = Declaration(key="feed", platform=IntegrationPlatform.BUTTON, name="Feed")
SHOW = Declaration(key="show", platform=IntegrationPlatform.SWITCH, name="Show", initial=True)
TEMP = Declaration(key="temp", platform=IntegrationPlatform.SENSOR, name="Temp", device_class="temperature", unit="°C")
HOME = Declaration(key="home", platform=IntegrationPlatform.BINARY_SENSOR, name="Home", device_class="presence")
TEMP_AS_ENUM = Declaration(
    key="temp", platform=IntegrationPlatform.SENSOR, name="Temp", device_class="enum", options=("hot", "cold")
)


ENTITY_MESSAGE_ADAPTER = TypeAdapter(EntityStateChangedWsMessage)

__all__ = ["db"]  # re-exposed as a fixture


def live_owner(service: IntegrationService) -> Any:
    """The ``Integration`` that holds ``my_app/kitchen``'s committed set."""
    return service._owners[("my_app", "kitchen")]


async def test_commit_persists_and_a_new_boot_restores_it(db: StateDb) -> None:
    service = await start_service(db)
    kitchen = owner()
    counts = await service.commit_instance(
        kitchen, [FEED, SHOW, TEMP, HOME], {"temp": EntityState(21.5, {"a": 1}), "home": EntityState(False, {})}
    )
    assert (counts.added, counts.kept, counts.removed) == (4, 0, 0)
    assert stored_rows(db) == [
        ("kitchen", "feed", "button", None, None),
        ("kitchen", "home", "binary_sensor", "false", "{}"),
        ("kitchen", "show", "switch", "true", "{}"),
        ("kitchen", "temp", "sensor", "21.5", '{"a": 1}'),
    ]

    rebooted = await start_service(db)
    assert rebooted.boot_id != service.boot_id
    assert rebooted.entity_revision == 0
    restored = {entity.declaration.key: entity.state for entity in rebooted.entities("my_app", "kitchen")}
    assert restored == {
        "feed": EntityState(),
        "home": EntityState(False, {}),
        "show": EntityState(True, {}),
        "temp": EntityState(21.5, {"a": 1}),
    }


async def test_entity_category_persists_and_updates_on_recommit(db: StateDb) -> None:
    service = await start_service(db)
    retrigger = Declaration(key="retrigger", platform=IntegrationPlatform.BUTTON, name="R", entity_category="config")
    await service.commit_instance(owner(), [retrigger], {})

    rebooted = await start_service(db)
    [restored] = rebooted.entities("my_app", "kitchen")
    assert restored.declaration == retrigger

    diagnostic = Declaration(
        key="retrigger", platform=IntegrationPlatform.BUTTON, name="R", entity_category="diagnostic"
    )
    await rebooted.commit_instance(owner(), [diagnostic], {})
    [updated] = (await start_service(db)).entities("my_app", "kitchen")
    assert updated.declaration.entity_category == "diagnostic"


async def test_icon_persists_and_updates_on_recommit(db: StateDb) -> None:
    service = await start_service(db)
    feeder = Declaration(key="feeder", platform=IntegrationPlatform.SENSOR, name="F", icon="mdi:cat")
    await service.commit_instance(owner(), [feeder], {})

    rebooted = await start_service(db)
    [restored] = rebooted.entities("my_app", "kitchen")
    assert restored.declaration == feeder

    await rebooted.commit_instance(
        owner(), [Declaration(key="feeder", platform=IntegrationPlatform.SENSOR, name="F")], {}
    )
    [updated] = (await start_service(db)).entities("my_app", "kitchen")
    assert updated.declaration.icon is None


async def test_recommit_keeps_state_ignores_new_initial_and_removes_dropped(db: StateDb) -> None:
    service = await start_service(db)
    await service.commit_instance(owner(), [FEED, SHOW, TEMP], {"temp": EntityState(21.5, {})})
    await service.set_job(live_owner(service), SHOW, EntityState(False, {}))

    rebooted = await start_service(db)
    off_by_default = Declaration(key="show", platform=IntegrationPlatform.SWITCH, name="Show", initial=False)
    counts = await rebooted.commit_instance(owner(), [off_by_default, TEMP], {})
    assert (counts.added, counts.kept, counts.removed) == (0, 2, 1)
    assert stored_rows(db) == [
        ("kitchen", "show", "switch", "false", "{}"),
        ("kitchen", "temp", "sensor", "21.5", "{}"),
    ]


async def test_restored_value_that_no_longer_fits_is_reset(db: StateDb, caplog: pytest.LogCaptureFixture) -> None:
    service = await start_service(db)
    await service.commit_instance(owner(), [TEMP], {"temp": EntityState(21.5, {"a": 1})})

    rebooted = await start_service(db)
    with caplog.at_level(logging.WARNING):
        await rebooted.commit_instance(owner(), [TEMP_AS_ENUM], {})
    assert rebooted.entities("my_app", "kitchen")[0].state == EntityState()
    assert stored_rows(db) == [("kitchen", "temp", "sensor", None, "{}")]
    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert (warning.app_key, warning.instance_name, warning.key) == ("my_app", "kitchen", "temp")  # pyright: ignore[reportAttributeAccessIssue]


async def mark_unavailable(service: IntegrationService, *declarations: Declaration) -> None:
    for declaration in declarations:
        await service.set_job(live_owner(service), declaration, UNAVAILABLE_STATE)


async def test_unavailable_entity_stores_its_value_less_state(db: StateDb) -> None:
    service = await start_service(db)
    await service.commit_instance(owner(), [SHOW, TEMP], {"temp": EntityState(21.5, {"a": 1})})
    await mark_unavailable(service, SHOW, TEMP)
    assert stored_rows(db) == [
        ("kitchen", "show", "switch", None, "{}"),
        ("kitchen", "temp", "sensor", None, "{}"),
    ]


async def test_reload_keeps_an_unavailable_mark(db: StateDb) -> None:
    """Spec 162 D2: an instance reload re-commits from memory, which still holds the mark."""
    service = await start_service(db)
    await service.commit_instance(owner(), [SHOW, TEMP], {})
    await mark_unavailable(service, SHOW, TEMP)

    await service.commit_instance(owner(), [SHOW, TEMP], {})
    assert [entity.state for entity in service.entities("my_app", "kitchen")] == [UNAVAILABLE_STATE, UNAVAILABLE_STATE]


async def test_restart_brings_an_unavailable_entity_back_unknown(db: StateDb, caplog: pytest.LogCaptureFixture) -> None:
    """Spec 162 D2/D3: the mark isn't stored, and a switch's restored ``None`` fits without a D12 reset warning."""
    service = await start_service(db)
    await service.commit_instance(owner(), [SHOW, TEMP], {})
    await mark_unavailable(service, SHOW, TEMP)

    rebooted = await start_service(db)
    with caplog.at_level(logging.WARNING):
        await rebooted.commit_instance(owner(), [SHOW, TEMP], {})
    states = {entity.declaration.key: entity.state for entity in rebooted.entities("my_app", "kitchen")}
    assert states == {"show": EntityState(), "temp": EntityState()}
    assert all(state.is_unknown for state in states.values())
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


async def test_switch_set_to_none_round_trips(db: StateDb) -> None:
    service = await start_service(db)
    await service.commit_instance(owner(), [SHOW], {"show": EntityState(None, {})})
    assert stored_rows(db) == [("kitchen", "show", "switch", None, "{}")]

    rebooted = await start_service(db)
    await rebooted.commit_instance(owner(), [SHOW], {})
    assert rebooted.entities("my_app", "kitchen")[0].state == EntityState()


async def test_switch_declared_unknown_round_trips(db: StateDb) -> None:
    starts_unknown = Declaration(key="show", platform=IntegrationPlatform.SWITCH, name="Show", initial=None)
    service = await start_service(db)
    await service.commit_instance(owner(), [starts_unknown], {})

    rebooted = await start_service(db)
    [entity] = rebooted.entities("my_app", "kitchen")
    assert entity.declaration.initial is None
    assert entity.state == EntityState()


@pytest.mark.parametrize(
    ("bad_attributes", "bad_value", "bad_options"),
    [('"not json"', "not json", '"not json"'), ("[1]", "{}", "5"), ('"text"', "[]", "[1, 2]")],
    ids=["syntax", "wrong-shape", "wrong-element-type"],
)
async def test_corrupt_stored_rows_load_as_defaults_or_are_skipped(
    db: StateDb, caplog: pytest.LogCaptureFixture, bad_attributes: str, bad_value: str, bad_options: str
) -> None:
    service = await start_service(db)
    second = Declaration(
        key="humid", platform=IntegrationPlatform.SENSOR, name="Humid", device_class="enum", options=("a",)
    )
    await service.commit_instance(owner(), [SHOW, TEMP, second], {"temp": EntityState(21.5, {})})
    doc = stored_documents(db)[("my_app", "kitchen")]
    records = {record["key"]: record for record in doc["entities"]}
    records["show"]["attributes"] = json.loads(bad_attributes)
    records["temp"]["value"] = bad_value
    records["humid"]["options"] = json.loads(bad_options)
    write_document(db, "kitchen", json.dumps(doc))

    with caplog.at_level(logging.WARNING):
        rebooted = await start_service(db)
    restored = {entity.declaration.key: entity.state for entity in rebooted.entities("my_app", "kitchen")}
    assert restored == {"show": EntityState(True, {}), "temp": EntityState()}
    warnings = {(r.instance_name, r.key) for r in caplog.records if r.levelno == logging.WARNING}  # pyright: ignore[reportAttributeAccessIssue]
    assert warnings == {("kitchen", "show"), ("kitchen", "temp"), ("kitchen", "humid")}


async def test_every_stored_document_loads_whether_or_not_its_instance_is_configured(db: StateDb) -> None:
    """No startup prune (spec 164 D8): an instance absent from the config keeps its values, and they load."""
    service = await start_service(db)
    await service.commit_instance(owner("kitchen"), [TEMP], {"temp": EntityState(1, {})})
    await service.commit_instance(owner("garage"), [TEMP, FEED], {"temp": EntityState(2, {})})

    rebooted = await start_service(db)

    assert [row[0] for row in stored_rows(db)] == ["garage", "garage", "kitchen"]
    assert [entity.state.value for entity in rebooted.entities("my_app", "garage") if entity.declaration == TEMP] == [2]
    assert "my_app" not in {owner_key[0] for owner_key in rebooted._owners}
    await rebooted.commit_instance(owner("garage"), [TEMP], {})
    assert [entity.state.value for entity in rebooted.entities("my_app", "garage")] == [2]


async def test_failed_commit_leaves_the_previous_set(db: StateDb, monkeypatch: pytest.MonkeyPatch) -> None:
    service = await start_service(db)
    first = owner()
    await service.commit_instance(first, [FEED, TEMP], {"temp": EntityState(1, {})})
    revision = service.entity_revision

    conn = service.entity_store.conn
    assert conn is not None
    monkeypatch.setattr(conn, "execute", fail_with_disk_error)
    second = owner()
    with pytest.raises(aiosqlite.OperationalError):
        await service.commit_instance(second, [SHOW], {"show": EntityState(False, {})})
    monkeypatch.undo()

    assert stored_rows(db) == [
        ("kitchen", "feed", "button", None, None),
        ("kitchen", "temp", "sensor", "1", "{}"),
    ]
    assert [entity.declaration.key for entity in service.entities("my_app", "kitchen")] == ["feed", "temp"]
    assert service.entity_revision == revision
    with pytest.raises(IntegrationHandleClosedError):
        await service.set_state(second, TEMP, EntityState(2, {}))


async def test_set_writes_once_and_rejects_a_replaced_owner(db: StateDb) -> None:
    service = await start_service(db)
    old, new = owner(), owner()
    await service.commit_instance(old, [TEMP], {})
    await service.commit_instance(new, [TEMP], {})
    with pytest.raises(IntegrationHandleClosedError):
        await service.set_state(old, TEMP, EntityState(5, {}))

    revision = service.entity_revision
    await service.set_state(new, TEMP, EntityState(5, {}))
    await service.set_state(new, TEMP, EntityState(5, {}))
    assert service.entity_revision == revision + 1
    assert stored_rows(db) == [("kitchen", "temp", "sensor", "5", "{}")]


async def test_dispatch_admits_only_a_live_owner_and_a_committed_key(
    db: StateDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = await start_service(db)
    integration = make_integration(service)
    monkeypatch.setattr(integration, "_register_listener", AsyncMock(return_value=MagicMock()))
    await integration.add_button("feed", name="Feed", on_press=async_noop)
    await integration.add_switch("show", name="Show", on_toggle=async_noop)
    await integration.add_sensor("temp", name="Temp")
    await integration.add_binary_sensor("home", name="Home")
    hassette = cast("MagicMock", db.hassette)
    hassette.send_event = AsyncMock()

    assert await service.dispatch_command("my_app", "kitchen", "feed", "button") is CommandDispatchResult.NOT_RUNNING
    await integration._commit_declarations()

    assert await service.dispatch_command("my_app", "kitchen", "nope", "button") is CommandDispatchResult.NOT_DECLARED
    assert await service.dispatch_command("my_app", "kitchen", "show", "button") is CommandDispatchResult.NOT_DECLARED
    hassette.send_event.assert_not_awaited()

    result = await service.dispatch_command("my_app", "kitchen", "show", "switch", True)
    assert result is CommandDispatchResult.DISPATCHED
    payload = hassette.send_event.await_args.args[0].payload.data
    assert (payload.key, payload.platform, payload.value) == ("show", "switch", True)

    with pytest.raises(ValueError, match="bool"):
        await service.dispatch_command("my_app", "kitchen", "show", "switch")
    with pytest.raises(ValueError, match="no commands"):
        await service.dispatch_command("my_app", "kitchen", "temp", "sensor")
    with pytest.raises(ValueError, match="no commands"):
        await service.dispatch_command("my_app", "kitchen", "home", "binary_sensor")

    await integration.on_shutdown()
    hassette.send_event.reset_mock()
    assert await service.dispatch_command("my_app", "kitchen", "feed", "button") is CommandDispatchResult.NOT_RUNNING
    hassette.send_event.assert_not_awaited()


async def test_command_after_a_commit_that_lands_after_shutdown_is_not_running(
    db: StateDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Process exit landing while the commit is in flight: the commit lands, but nothing owns it."""
    service = await start_service(db)
    integration = make_integration(service)
    monkeypatch.setattr(integration, "_register_listener", AsyncMock(return_value=MagicMock()))
    await integration.add_button("feed", name="Feed", on_press=async_noop)
    hassette = cast("MagicMock", db.hassette)
    hassette.send_event = AsyncMock()
    commit, release = await hold_commit(service, integration, monkeypatch)
    await integration.on_shutdown()
    release.set()
    await commit

    assert [entity.declaration.key for entity in service.entities("my_app", "kitchen")] == ["feed"]
    assert await service.dispatch_command("my_app", "kitchen", "feed", "button") is CommandDispatchResult.NOT_RUNNING
    hassette.send_event.assert_not_awaited()


async def test_instance_that_declared_nothing_is_running_but_has_no_such_key(db: StateDb) -> None:
    service = await start_service(db)
    integration = make_integration(service)
    await integration._commit_declarations()
    assert service.admit_command("my_app", "kitchen", "feed", IntegrationPlatform.BUTTON, None) is (
        CommandDispatchResult.NOT_DECLARED
    )
    await integration.on_shutdown()
    assert service.admit_command("my_app", "kitchen", "feed", IntegrationPlatform.BUTTON, None) is (
        CommandDispatchResult.NOT_RUNNING
    )


async def test_closed_integration_with_nothing_to_commit_does_not_reclaim(db: StateDb) -> None:
    service = await start_service(db)
    integration = make_integration(service)
    await integration.on_shutdown()

    assert await integration._commit_declarations() is None

    assert integration._closed
    assert service.admit_command("my_app", "kitchen", "feed", IntegrationPlatform.BUTTON, None) is (
        CommandDispatchResult.NOT_RUNNING
    )


async def declare_temp(integration: Integration, value: float | None = None) -> IntegrationSensor:
    sensor = await integration.add_sensor("temp", name="Temp", unit="°C", device_class="temperature")
    if value is not None:
        await sensor.set(value)
    return sensor


async def committed_temp(service: IntegrationService, value: float | None = None) -> IntegrationSensor:
    """Declare ``temp`` (optionally setting it during init) on a new ``Integration`` and commit it."""
    integration = make_integration(service)
    temp = await declare_temp(integration, value)
    await integration._commit_declarations()
    return temp


async def fail_with_disk_error(*_: Any) -> Any:
    raise aiosqlite.OperationalError("disk I/O error")


def gate(target: Any, name: str, monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    """Hold ``target.name`` (an async method) at its start; returns ``(entered, release)``."""
    entered, release = asyncio.Event(), asyncio.Event()
    original = getattr(target, name)

    async def held(*args: Any) -> Any:
        entered.set()
        await release.wait()
        return await original(*args)

    monkeypatch.setattr(target, name, held)
    return entered, release


async def hold_commit(
    service: IntegrationService, integration: Integration, monkeypatch: pytest.MonkeyPatch
) -> tuple[asyncio.Task[CommitCounts | None], asyncio.Event]:
    """Start ``integration``'s commit and hold its write at the start; returns ``(commit task, release)``."""
    entered, release = gate(service, "persist_instance_set", monkeypatch)
    commit = asyncio.create_task(integration._commit_declarations())
    await asyncio.wait_for(entered.wait(), timeout=1)
    return commit, release


async def flush_writer(service: IntegrationService) -> None:
    """Wait until every write queued before this call has run."""
    await service.run_write(async_noop())


async def test_commit_lands_when_its_caller_is_cancelled(db: StateDb, monkeypatch: pytest.MonkeyPatch) -> None:
    service = await start_service(db)
    integration = make_integration(service)
    temp = await declare_temp(integration, 21.5)
    task, release = await hold_commit(service, integration, monkeypatch)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()

    await wait_for(lambda: service.is_owner(integration), desc="commit landed")
    assert temp.value == 21.5
    assert stored_rows(db) == [("kitchen", "temp", "sensor", "21.5", "{}")]


async def test_started_set_takes_effect_when_its_caller_is_cancelled(
    db: StateDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = await start_service(db)
    temp = await committed_temp(service)
    entered, release = gate(service, "persist_state", monkeypatch)

    task = asyncio.create_task(temp.set(30))
    await asyncio.wait_for(entered.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    await flush_writer(service)

    assert temp.value == 30
    assert stored_rows(db) == [("kitchen", "temp", "sensor", "30", "{}")]


async def test_queued_set_is_withdrawn_when_its_caller_is_cancelled(
    db: StateDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = await start_service(db)
    temp = await committed_temp(service, 1)

    busy, free = asyncio.Event(), asyncio.Event()

    async def occupy_writer() -> None:
        busy.set()
        await free.wait()

    blocker = asyncio.create_task(service.run_write(occupy_writer()))
    await asyncio.wait_for(busy.wait(), timeout=1)
    submitted = asyncio.Event()
    run_write = service.run_write

    async def signalled_run_write(coro: Coroutine[Any, Any, Any]) -> Any:
        submitted.set()
        return await run_write(coro)

    monkeypatch.setattr(service, "run_write", signalled_run_write)
    task = asyncio.create_task(temp.set(99))
    await asyncio.wait_for(submitted.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    free.set()
    await blocker
    await flush_writer(service)

    assert temp.value == 1
    assert stored_rows(db) == [("kitchen", "temp", "sensor", "1", "{}")]


async def test_concurrent_sets_leave_memory_equal_to_the_stored_row(db: StateDb) -> None:
    service = await start_service(db)
    temp = await committed_temp(service)

    await asyncio.gather(*(temp.set(value) for value in range(10)))

    [row] = stored_rows(db)
    assert row[3] == json.dumps(temp.value)


async def test_stop_during_the_commit_keeps_the_set_and_closes_the_handles(
    db: StateDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = await start_service(db)
    integration = make_integration(service)
    temp = await declare_temp(integration, 5)
    task, release = await hold_commit(service, integration, monkeypatch)
    await integration.on_shutdown()
    with pytest.raises(IntegrationHandleClosedError):
        await temp.set(7)
    release.set()
    await task

    assert [entity.state.value for entity in service.entities("my_app", "kitchen")] == [5]
    assert not service.is_owner(integration)
    with pytest.raises(IntegrationHandleClosedError):
        _ = temp.value
    with pytest.raises(IntegrationHandleClosedError):
        await temp.set(6)


async def test_failed_commit_closes_the_handles_and_discards_pending_values(
    db: StateDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = await start_service(db)
    integration = make_integration(service)
    temp = await declare_temp(integration, 5)

    monkeypatch.setattr(service, "persist_instance_set", fail_with_disk_error)
    with pytest.raises(aiosqlite.OperationalError):
        await integration._commit_declarations()
    monkeypatch.undo()

    with pytest.raises(IntegrationHandleClosedError):
        _ = temp.value
    with pytest.raises(IntegrationHandleClosedError):
        await temp.set(6)

    retried = make_integration(service)
    retried_temp = await declare_temp(retried)
    await retried._commit_declarations()
    assert retried_temp.value is None


async def test_instance_that_declares_nothing_writes_nothing(db: StateDb) -> None:
    service = await start_service(db)
    assert await make_integration(service)._commit_declarations() is None
    assert service.entity_revision == 0
    assert stored_rows(db) == []

    integration = make_integration(service)
    await declare_temp(integration)
    await integration._commit_declarations()
    await integration.on_shutdown()

    counts = await make_integration(service)._commit_declarations()
    assert counts is not None
    assert counts.removed == 1
    assert stored_rows(db) == []


async def test_attributes_are_copied_in_and_out(db: StateDb) -> None:
    service = await start_service(db)
    temp = await committed_temp(service)

    attributes: dict[str, Any] = {"history": [1]}
    await temp.set(1, attributes=attributes)
    attributes["history"].append(2)
    temp.attributes["history"].append(3)  # pyright: ignore[reportIndexIssue]

    assert temp.attributes == {"history": [1]}
    await temp.set(1, attributes={"history": [1, 2]})
    assert stored_rows(db) == [("kitchen", "temp", "sensor", "1", '{"history": [1, 2]}')]


async def test_open_failure_that_is_not_corruption_fails_startup(db: StateDb, monkeypatch: pytest.MonkeyPatch) -> None:
    """A permissions, I/O or full-disk error propagates (spec 164 D4); only a corruption code becomes a refusal."""
    monkeypatch.setattr(EntityStore, "connect_and_load", fail_with_disk_error)
    with pytest.raises(aiosqlite.OperationalError):
        await start_service(db)


async def test_set_racing_the_commit_lands_after_it(db: StateDb) -> None:
    service = await start_service(db)
    integration = make_integration(service)
    temp = await declare_temp(integration, 1)

    await asyncio.gather(integration._commit_declarations(), temp.set(2))

    assert temp.value == 2
    assert stored_rows(db) == [("kitchen", "temp", "sensor", "2", "{}")]


async def test_set_waiting_on_a_commit_that_fails_raises_closed(db: StateDb) -> None:
    service = await start_service(db)
    integration = make_integration(service)
    temp = await declare_temp(integration, 1)
    service.persist_instance_set = fail_with_disk_error  # pyright: ignore[reportAttributeAccessIssue]

    commit, write = await asyncio.gather(integration._commit_declarations(), temp.set(2), return_exceptions=True)

    assert isinstance(commit, aiosqlite.OperationalError)
    assert isinstance(write, IntegrationHandleClosedError)


async def test_set_waiting_on_a_commit_when_the_instance_stops_raises_closed(
    db: StateDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = await start_service(db)
    integration = make_integration(service)
    temp = await declare_temp(integration, 1)
    commit, release = await hold_commit(service, integration, monkeypatch)
    write = asyncio.create_task(temp.set(2))
    await asyncio.sleep(0)
    await integration.on_shutdown()
    release.set()
    await commit

    with pytest.raises(IntegrationHandleClosedError):
        await write
    assert [entity.state.value for entity in service.entities("my_app", "kitchen")] == [1]


async def test_read_during_the_commit_returns_the_value_set_during_init(
    db: StateDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = await start_service(db)
    integration = make_integration(service)
    temp = await declare_temp(integration, 21.5)
    commit, release = await hold_commit(service, integration, monkeypatch)
    assert temp.value == 21.5
    release.set()
    await commit
    assert temp.value == 21.5


async def test_declaration_is_recorded_only_once_its_listener_is_registered(
    db: StateDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = await start_service(db)
    integration = make_integration(service)
    await declare_temp(integration)
    subscription = MagicMock()

    async def registered(*_: Any) -> Any:
        return subscription

    monkeypatch.setattr(integration, "_register_listener", registered)
    entered, release = gate(integration, "_register_listener", monkeypatch)
    adding = asyncio.create_task(integration.add_button("feed", name="Feed", on_press=async_noop))
    await asyncio.wait_for(entered.wait(), timeout=1)

    await integration._commit_declarations()
    release.set()
    with pytest.raises(IntegrationDeclarationClosedError):
        await adding

    assert [entity.declaration.key for entity in service.entities("my_app", "kitchen")] == ["temp"]
    subscription.cancel.assert_called_once_with()


async def test_concurrent_declarations_of_one_key_reject_the_second(
    db: StateDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = await start_service(db)
    integration = make_integration(service)

    async def registered(*_: Any) -> Any:
        await asyncio.sleep(0)
        return MagicMock()

    monkeypatch.setattr(integration, "_register_listener", registered)
    first = integration.add_button("feed", name="Feed", on_press=async_noop)
    second = integration.add_button("feed", name="Feed", on_press=async_noop)

    results = await asyncio.gather(first, second, return_exceptions=True)

    assert sum(isinstance(result, ValueError) for result in results) == 1
    await integration._commit_declarations()
    assert [entity.declaration.key for entity in service.entities("my_app", "kitchen")] == ["feed"]


async def register_ws_queue(db: StateDb) -> asyncio.Queue[WsQueueItem]:
    """Wire a real ``RuntimeQueryService`` onto the mock hassette and register one ``/ws`` client queue."""
    runtime = create_mock_runtime_query_service(cast("MagicMock", db.hassette))
    return await runtime.register_ws_client()


def drain(queue: asyncio.Queue[WsQueueItem]) -> list[EntityStateChangedWsMessage]:
    messages = []
    while not queue.empty():
        message = queue.get_nowait()
        assert isinstance(message, dict), f"expected a broadcast message, got {message!r}"
        messages.append(ENTITY_MESSAGE_ADAPTER.validate_python(message))
    return messages


async def test_sets_reach_ws_clients_in_revision_order(db: StateDb) -> None:
    service = await start_service(db)
    await service.commit_instance(owner(), [SHOW, TEMP], {})
    queue = await register_ws_queue(db)
    live = live_owner(service)

    await asyncio.gather(*(service.set_state(live, TEMP, EntityState(value, {})) for value in range(5)))
    # Published inside the write job itself, so it's queued the moment the job returns, with no loop tick between.
    await service.set_job(live, SHOW, EntityState(False, {"by": "test"}))
    assert queue.qsize() == 6

    messages = drain(queue)
    assert [m.data.entity_revision for m in messages] == list(range(2, 8))
    assert [m.data.entity.value for m in messages] == [0, 1, 2, 3, 4, False]
    last = messages[-1].data
    assert (last.boot_id, last.entity_revision) == (service.boot_id, service.entity_revision)
    assert (last.app_key, last.instance_name) == ("my_app", "kitchen")
    assert (last.entity.key, last.entity.platform, last.entity.attributes) == ("show", "switch", {"by": "test"})


async def test_unchanged_set_and_declaration_commit_publish_nothing(db: StateDb) -> None:
    service = await start_service(db)
    queue = await register_ws_queue(db)
    await service.commit_instance(owner(), [TEMP], {"temp": EntityState(5, {})})
    await service.set_state(live_owner(service), TEMP, EntityState(5, {}))

    assert service.entity_revision == 1
    assert queue.empty()


async def test_unavailable_reaches_ws_clients_once_and_the_next_set_clears_it(db: StateDb) -> None:
    service = await start_service(db)
    await service.commit_instance(owner(), [TEMP], {"temp": EntityState(5, {"a": 1})})
    queue = await register_ws_queue(db)
    live = live_owner(service)

    await service.set_job(live, TEMP, UNAVAILABLE_STATE)
    await service.set_job(live, TEMP, UNAVAILABLE_STATE)  # Already unavailable: publishes nothing.
    await service.set_job(live, TEMP, EntityState(5, {"a": 1}))

    entities = [m.data.entity for m in drain(queue)]
    assert [(e.available, e.value, e.attributes) for e in entities] == [(False, None, {}), (True, 5, {"a": 1})]


async def test_failed_set_publishes_nothing(db: StateDb, monkeypatch: pytest.MonkeyPatch) -> None:
    service = await start_service(db)
    await service.commit_instance(owner(), [TEMP], {})
    queue = await register_ws_queue(db)
    monkeypatch.setattr(service.entity_store, "write_instance", fail_with_disk_error)

    with pytest.raises(aiosqlite.OperationalError):
        await service.set_state(live_owner(service), TEMP, EntityState(5, {}))
    assert queue.empty()
