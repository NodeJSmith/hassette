"""Raising predicates on duration-hold paths are recorded and routed like the main dispatch path.

Covers ``DurationHoldManager.hold_matches`` (reached via the duration-fire recheck),
``DurationHoldManager.immediate_fire_task`` and a hold's cancel listener, all wired to
``BusService.record_predicate_failure_safely``.
"""

import asyncio
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from hassette_wire import ExecutionStatus

from hassette.bus.error_context import BusErrorContext
from hassette.bus.listeners import Listener
from hassette.core.bus_service import BusService
from hassette.core.execution_record import SYNTHETIC_ORIGIN
from hassette.event_handling import predicates as P
from hassette.testing import create_state_change_event, make_state_dict, wait_for
from tests.support.factories import make_mock_event, make_mock_invoking_executor
from tests.support.helpers import create_listener, make_delivery
from tests.unit.core._fixtures_bus_scheduler import make_bus_service

if TYPE_CHECKING:
    from hassette.events import HassStateDict


ENTITY_ID = "light.kitchen"
TOPIC = f"hass.event.state_changed.{ENTITY_ID}"


pytestmark = pytest.mark.usefixtures("wall_clock_instance")


def make_service_with_state() -> BusService:
    """BusService whose duration-hold manager reads an 'on' state and records via the real path."""
    svc = make_bus_service()
    cast("MagicMock", svc.hassette).try_session_id.return_value = 7
    svc._executor.invoke_error_handler = AsyncMock()
    svc._duration_hold.state_reader = lambda _entity_id: cast("HassStateDict", make_state_dict(ENTITY_ID, "on"))
    return svc


def executor_mock(svc: BusService) -> MagicMock:
    """``make_bus_service`` replaces the executor with a ``MagicMock``; expose it as one for assertions."""
    return cast("MagicMock", svc._executor)


def raising_predicate(_event: object) -> bool:
    raise ValueError("predicate boom")


async def on_error(_ctx: BusErrorContext) -> None:
    pass


def make_registered_listener(db_id: int, **kwargs: Any) -> Listener:
    """Listener on ``TOPIC``/``ENTITY_ID`` with a DB id, so telemetry records can be attributed."""
    listener = create_listener(topic=TOPIC, entity_id=ENTITY_ID, **kwargs)
    listener.mark_registered(db_id)
    return listener


async def run_immediate_fire(svc: BusService, listener: Listener) -> None:
    """Call ``immediate_fire_task`` with the listener's own ``entity_watch``, as ``BusService.add_listener`` does."""
    assert listener.entity_watch is not None
    await svc._duration_hold.immediate_fire_task(listener, listener.entity_watch)


def assert_error_recorded_and_routed(svc: BusService, listener: Listener) -> None:
    executor_mock(svc).enqueue_record.assert_called_once()
    record = executor_mock(svc).enqueue_record.call_args[0][0]
    assert record.kind == "handler"
    assert record.status is ExecutionStatus.ERROR
    assert record.error_type == "ValueError"
    assert record.error_message == "predicate boom"
    assert record.listener_id == listener.db_id
    assert record.session_id == 7
    # Both paths evaluate a synthetic event built from the cached state: the row says so (spec 147 D7).
    assert record.trigger_origin == SYNTHETIC_ORIGIN
    assert record.trigger_old_value is None
    assert record.trigger_new_value == "on"

    executor_mock(svc).invoke_error_handler.assert_awaited_once()
    handler, ctx, owner = executor_mock(svc).invoke_error_handler.await_args[0]
    assert handler is on_error
    assert owner is listener.invoker.task_bucket.parent
    assert isinstance(ctx, BusErrorContext)
    assert isinstance(ctx.exception, ValueError)
    assert ctx.topic == TOPIC
    assert ctx.execution_id == record.execution_id
    executor_mock(svc).execute.assert_not_called()


async def test_raising_hold_predicate_on_duration_fire_is_recorded_and_routed() -> None:
    svc = make_service_with_state()
    listener = make_registered_listener(11, duration=60.0, hold_predicate=raising_predicate, error_handler=on_error)
    assert listener.entity_watch is not None
    mock_timer = MagicMock()
    listener.entity_watch._timer = mock_timer

    svc._duration_hold.start_duration_timer(make_delivery(listener, make_mock_event()))
    on_fire = mock_timer.start.call_args[0][0]
    await on_fire()
    await asyncio.sleep(0)

    assert_error_recorded_and_routed(svc, listener)


async def test_raising_predicate_on_immediate_fire_is_recorded_and_routed() -> None:
    svc = make_service_with_state()
    listener = make_registered_listener(12, immediate=True, where=raising_predicate, error_handler=on_error)

    await run_immediate_fire(svc, listener)
    await asyncio.sleep(0)

    assert_error_recorded_and_routed(svc, listener)


async def test_raising_predicate_on_immediate_fire_routes_to_app_level_handler() -> None:
    svc = make_service_with_state()
    listener = make_registered_listener(
        13, immediate=True, where=raising_predicate, app_error_handler_resolver=lambda: on_error
    )

    await run_immediate_fire(svc, listener)
    await asyncio.sleep(0)

    assert_error_recorded_and_routed(svc, listener)


async def test_synthetic_event_build_failure_is_log_only() -> None:
    """With no event to hand an error handler, a synthetic-event build failure only logs."""
    svc = make_service_with_state()

    def broken_factory(_entity_id: str, _state: object) -> object:
        raise RuntimeError("build boom")

    svc._duration_hold.make_synthetic_event = broken_factory  # pyright: ignore[reportAttributeAccessIssue]
    listener = create_listener(topic=TOPIC, entity_id=ENTITY_ID, immediate=True, error_handler=on_error)

    await run_immediate_fire(svc, listener)
    await asyncio.sleep(0)

    executor_mock(svc).enqueue_record.assert_not_called()
    executor_mock(svc).invoke_error_handler.assert_not_called()


async def test_post_predicate_failure_on_immediate_fire_is_log_only() -> None:
    """A failure after the predicate matched (here: elapsed computation) is not a predicate failure."""
    svc = make_service_with_state()

    def broken_elapsed(_state: object, _config: object) -> float:
        raise RuntimeError("elapsed boom")

    svc._duration_hold.compute_elapsed = broken_elapsed  # pyright: ignore[reportAttributeAccessIssue]
    listener = create_listener(topic=TOPIC, entity_id=ENTITY_ID, immediate=True, duration=60.0, error_handler=on_error)

    await run_immediate_fire(svc, listener)
    await asyncio.sleep(0)

    executor_mock(svc).enqueue_record.assert_not_called()
    executor_mock(svc).invoke_error_handler.assert_not_called()


async def test_raising_hold_predicate_on_cancel_event_is_recorded_and_routed() -> None:
    """A hold predicate raising on a live event during a hold is the held listener's error and ends the hold."""
    svc = make_service_with_state()
    svc._executor.execute = make_mock_invoking_executor().execute
    # The hold's cancel listener is built on the service's bucket; run its async handler as-is.
    svc.task_bucket.make_async_adapter = MagicMock(side_effect=lambda fn: fn)
    svc._miss_recorder = MagicMock()
    holds_on = P.StateTo("on")

    def raises_on_off(event: Any) -> bool:
        if event.payload.data.new_state_value == "off":
            raise ValueError("predicate boom")
        return holds_on(event)

    listener = create_listener(
        topic=TOPIC,
        entity_id=ENTITY_ID,
        duration=60.0,
        where=holds_on,
        hold_predicate=raises_on_off,
        error_handler=on_error,
    )
    listener.mark_registered(14)
    assert listener.entity_watch is not None
    svc.add_listener(listener, svc.build_registration(listener))
    timer = listener.entity_watch.timer

    await svc.dispatch(
        "hass.event.state_changed", create_state_change_event(entity_id=ENTITY_ID, old_value="off", new_value="on")
    )
    await wait_for(lambda: timer.is_active, desc="hold started")
    await svc.dispatch(
        "hass.event.state_changed", create_state_change_event(entity_id=ENTITY_ID, old_value="on", new_value="off")
    )
    await wait_for(lambda: not timer.is_active, desc="hold ended")
    await asyncio.sleep(0)
    listener.cancel()

    executor_mock(svc).enqueue_record.assert_called_once()
    record = executor_mock(svc).enqueue_record.call_args[0][0]
    assert record.status is ExecutionStatus.ERROR
    assert record.error_message == "predicate boom"
    assert record.listener_id == listener.db_id
    # The cancel listener evaluates the live event, so the row is not labelled synthetic.
    assert record.trigger_origin != SYNTHETIC_ORIGIN
    executor_mock(svc).invoke_error_handler.assert_awaited_once()
    assert executor_mock(svc).invoke_error_handler.await_args[0][0] is on_error
    # A raise is an error run, not a near-miss.
    reporter = svc._miss_recorder.reporter_for.return_value
    assert all(call.args[0] != "hold_cancelled" for call in reporter.call_args_list)
