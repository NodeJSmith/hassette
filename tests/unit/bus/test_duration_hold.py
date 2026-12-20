"""Unit tests for DurationHoldManager and compute_elapsed.

Tests cover:
- DurationHoldManager is constructable with mock callbacks (sync)
- immediate_fire_task calls state_reader, builds a synthetic delivery, dispatches (async)
- immediate_fire_task returns early when state_reader returns None (async)
- start_duration_timer increments duration_timers_active and starts timer
- hold_matches delegates to hold_predicate or falls back to listener.matches
- create_cancel_listener inserts route and returns Subscription (async)
- compute_elapsed edge cases (attribute listener → 0.0, missing last_changed → 0.0)
"""

import logging
from collections.abc import Callable
from typing import Any, cast
from unittest.mock import MagicMock

import pytest

from hassette.bus.duration_hold import DurationHoldManager
from hassette.bus.listeners import EntityWatch, Listener, Subscription
from hassette.bus.router import Router
from hassette.clock import Clock
from hassette.core.duration_hold_adapters import compute_elapsed, make_synthetic_state_event, strip_old_state
from hassette.events.hass.hass import RawStateChangeEvent
from hassette.events.hass.raw import HassStateDict
from hassette.events.metadata import stamp_websocket_generation
from hassette.testing import create_state_change_event, make_state_dict
from tests.support.factories import make_mock_event, make_mock_executor
from tests.support.helpers import create_listener, make_delivery, make_task_bucket

pytestmark = pytest.mark.usefixtures("wall_clock_instance")


def make_config_resolver(value: float | None = 30.0) -> Callable[[], float | None]:
    """Create a config_resolver callable returning a fixed value."""
    return MagicMock(return_value=value)


def make_state_reader(
    state: dict[str, Any] | None = None,
) -> Callable[[str], HassStateDict | None]:
    """Create a state_reader callable returning a fixed state dict."""
    return MagicMock(return_value=state)


def make_remove_listener() -> MagicMock:
    """Create a mock remove_listener callable."""
    return MagicMock()


def make_manager(
    state: dict[str, Any] | None = None,
    remove_listener: Callable[[Listener], None] | None = None,
    task_bucket: Any = None,
    executor: Any = None,
    router: Router | None = None,
) -> DurationHoldManager:
    """Build a DurationHoldManager with default mocks."""
    if remove_listener is None:
        remove_listener = make_remove_listener()
    if task_bucket is None:
        task_bucket = make_task_bucket()
    if executor is None:
        executor = make_mock_executor()
    if router is None:
        router = Router()
    return DurationHoldManager(
        executor=executor,
        config_resolver=make_config_resolver(),
        state_reader=make_state_reader(state),
        remove_listener=remove_listener,
        router=router,
        task_bucket=task_bucket,
        logger=logging.getLogger("test"),
        make_synthetic_event=make_synthetic_state_event,
        compute_elapsed=compute_elapsed,
        record_predicate_failure=MagicMock(),
    )


def make_listener_with_mock_timer(
    entity_id: str = "light.kitchen",
    duration: float = 60.0,
    task_bucket: Any = None,
    hold_predicate: Any = None,
) -> tuple[Listener, MagicMock, Any]:
    """Build a Listener with entity_watch set and a MagicMock attached as its timer.

    Creates a task_bucket internally when one isn't passed — pass one in when a test needs
    to reuse the same bucket for the listener and its owning manager/router.

    Returns (listener, mock_timer, task_bucket).
    """
    if task_bucket is None:
        task_bucket = make_task_bucket()
    listener = create_listener(
        topic=f"hass.event.state_changed.{entity_id}",
        entity_id=entity_id,
        duration=duration,
        task_bucket=task_bucket,
        hold_predicate=hold_predicate,
    )
    assert listener.entity_watch is not None
    mock_timer = MagicMock()
    listener.entity_watch._timer = mock_timer
    return listener, mock_timer, task_bucket


def arm_duration_timer(
    *,
    state: dict[str, Any] | None = None,
    duration: float = 60.0,
    remove_listener: Callable[[Listener], None] | None = None,
) -> tuple[DurationHoldManager, MagicMock, MagicMock]:
    """Build a manager + light.kitchen duration listener and call start_duration_timer.

    Collapses TestStartDurationTimer's shared arrange block: every test in that class builds a
    manager (optionally state-seeded) with a mock executor and a listener+mock-timer pair
    before calling start_duration_timer and then asserting on duration_timers_active or
    triggering the mocked timer's on_fire callback via ``mock_timer.start.call_args[0][0]``.
    Returns ``(manager, mock_timer, executor)``. ``remove_listener`` lets a caller override
    ``manager.remove_listener`` before the timer starts, for the one test that needs it.
    """
    executor = make_mock_executor()
    manager = make_manager(state=state, remove_listener=remove_listener, executor=executor)
    listener, mock_timer, _task_bucket = make_listener_with_mock_timer(duration=duration)
    manager.start_duration_timer(make_delivery(listener, make_mock_event()))
    return manager, mock_timer, executor


def arm_remaining_duration_timer(
    *, state: dict[str, Any] | None = None, duration: float = 60.0, remaining: float = 30.0
) -> tuple[DurationHoldManager, MagicMock, MagicMock]:
    """Same as ``arm_duration_timer`` but passes ``override_duration=remaining`` to ``start_duration_timer``."""
    executor = make_mock_executor()
    manager = make_manager(state=state, executor=executor)
    listener, mock_timer, _task_bucket = make_listener_with_mock_timer(duration=duration)
    manager.start_duration_timer(make_delivery(listener, make_mock_event()), override_duration=remaining)
    return manager, mock_timer, executor


async def run_immediate_fire(manager: DurationHoldManager, listener: Listener) -> None:
    """Call ``immediate_fire_task`` with the listener's own ``entity_watch``, as ``BusService`` does."""
    assert listener.entity_watch is not None
    await manager.immediate_fire_task(listener, listener.entity_watch)


def immediate_listener_with_report(
    cached_state: str, **listener_kwargs: Any
) -> tuple[DurationHoldManager, Listener, MagicMock]:
    """Build a manager caching light.kitchen at ``cached_state`` and an ``immediate=True`` light.kitchen listener
    whose drop reporter is a ``MagicMock``; return ``(manager, listener, report)``.

    For the immediate-fire near-miss tests, which vary only the listener's ``once``/``where`` and the cached state.
    """
    manager = make_manager(state=make_state_dict("light.kitchen", cached_state), executor=make_mock_executor())
    listener = create_listener(
        topic="hass.event.state_changed.light.kitchen", entity_id="light.kitchen", immediate=True, **listener_kwargs
    )
    report = MagicMock()
    listener.invoker.report_drop = report
    return manager, listener, report


def single_drop_report(report: MagicMock, reason: str, cached_state: str) -> dict[str, Any]:
    """Assert ``report`` was called once for ``reason`` with an event whose new state is ``cached_state``.

    Returns the call's keyword arguments (``filter_index``/``is_synthetic``) for the caller to check.
    """
    report.assert_called_once()
    (got_reason, event), kwargs = report.call_args
    assert got_reason == reason
    assert event.payload.data.new_state["state"] == cached_state
    return kwargs


async def fire_mock_timer(mock_timer: MagicMock) -> None:
    """Invoke the on_fire callback captured by mock_timer.start (``mock_timer.start.call_args[0][0]``).

    Used after arm_duration_timer/arm_remaining_duration_timer to trigger the timer's fire path;
    the caller asserts on duration_timers_active (and/or the executor) afterward.
    """
    on_fire = mock_timer.start.call_args[0][0]
    await on_fire()


def hold_matches_with_predicate(
    hold_predicate: Callable[[object], bool], *, duration: float = 5.0
) -> tuple[bool | None, MagicMock]:
    """Build a light.kitchen duration listener with `hold_predicate` set, call hold_matches with a
    fresh mock event, and return ``(result, event)``.

    Collapses the shared arrange block for TestHoldMatches's hold_predicate-set cases — the
    predicate itself (and whether it raises) is the only thing each of those tests varies. The
    event is returned, not just the result, because one caller needs to assert the predicate was
    invoked with that exact event object.
    """
    manager = make_manager()
    listener = create_listener(
        topic="hass.event.state_changed.light.kitchen",
        entity_id="light.kitchen",
        duration=duration,
        hold_predicate=hold_predicate,
    )
    event = MagicMock()
    result = manager.hold_matches(listener, event)
    return result, event


def compute_elapsed_for(state: dict[str, Any], *, duration: float = 60.0) -> float:
    """Build the standard light.kitchen EntityWatch and call compute_elapsed.

    Collapses the ``watch = EntityWatch(...)`` + ``compute_elapsed(state, watch)`` pair shared by
    several TestComputeElapsed cases — those tests all target the same entity_id and duration;
    only the `state` dict (built to control ``last_changed`` precisely) varies per test.
    """
    watch = EntityWatch(entity_id="light.kitchen", duration=duration)
    return compute_elapsed(cast("HassStateDict", state), watch)


class TestConstruction:
    def test_constructable_with_mock_callbacks(self) -> None:
        """DurationHoldManager is constructable with mock callbacks (no BusService import)."""
        manager = make_manager()
        assert manager is not None
        assert manager.duration_timers_active == 0

    def test_duration_timers_active_starts_at_zero(self) -> None:
        """duration_timers_active property returns 0 before any timers are started."""
        manager = make_manager()
        assert manager.duration_timers_active == 0


class TestImmediateFireTask:
    async def test_returns_early_when_state_reader_returns_none(self) -> None:
        """immediate_fire_task returns early (no dispatch) when state_reader returns None."""
        executor = make_mock_executor()
        manager = make_manager(executor=executor)
        listener = create_listener(
            topic="hass.event.state_changed.light.kitchen",
            entity_id="light.kitchen",
            immediate=True,
        )

        await run_immediate_fire(manager, listener)

        executor.execute.assert_not_called()

    async def test_calls_state_reader_and_dispatches(self) -> None:
        """immediate_fire_task calls state_reader and dispatches when state exists and predicate matches."""
        executor = make_mock_executor()
        state = make_state_dict("light.kitchen", "on")
        manager = make_manager(state=state, executor=executor)
        listener = create_listener(
            topic="hass.event.state_changed.light.kitchen",
            entity_id="light.kitchen",
            immediate=True,
        )

        await run_immediate_fire(manager, listener)

        executor.execute.assert_called_once()

    async def test_removes_listener_on_once_after_non_duration_fire(self) -> None:
        """immediate_fire_task calls remove_listener when once=True after non-duration dispatch."""
        executor = make_mock_executor()
        state = make_state_dict("light.kitchen", "on")
        remove_listener = make_remove_listener()
        manager = make_manager(state=state, executor=executor, remove_listener=remove_listener)
        listener = create_listener(
            topic="hass.event.state_changed.light.kitchen",
            entity_id="light.kitchen",
            immediate=True,
            once=True,
        )

        await run_immediate_fire(manager, listener)

        remove_listener.assert_called_once_with(listener)

    async def test_dropped_immediate_fire_is_reported_as_synthetic(self) -> None:
        """An immediate fire the invoker drops reports the cached-state event as synthetic (spec 147 D7)."""
        manager, listener, report = immediate_listener_with_report("on", once=True)
        listener.invoker.mark_fired()

        await run_immediate_fire(manager, listener)

        report.assert_called_once()
        assert report.call_args.args[0] == "once_spent"
        assert report.call_args.kwargs == {"filter_index": None, "is_synthetic": True}

    async def test_does_not_dispatch_when_predicate_does_not_match(self) -> None:
        """immediate_fire_task does not dispatch when listener predicate returns False."""
        executor = make_mock_executor()
        state = make_state_dict("light.kitchen", "off")

        # Predicate that never matches
        never_match = MagicMock(return_value=False)

        manager = make_manager(state=state, executor=executor)
        listener = create_listener(
            topic="hass.event.state_changed.light.kitchen",
            entity_id="light.kitchen",
            immediate=True,
            where=never_match,
        )

        await run_immediate_fire(manager, listener)

        executor.execute.assert_not_called()

    async def test_filter_rejection_is_reported_as_synthetic_filter_miss(self) -> None:
        """A cached state a filter rejects is a ``filter`` near-miss naming that filter (spec 151)."""
        manager, listener, report = immediate_listener_with_report("off", where=lambda _ev: False)

        await run_immediate_fire(manager, listener)

        assert single_drop_report(report, "filter", "off") == {"filter_index": 0, "is_synthetic": True}

    async def test_raising_filter_is_not_a_near_miss(self) -> None:
        """A raising predicate on the immediate-fire path is a predicate failure, not a near-miss."""

        def boom(_ev: object) -> bool:
            raise ValueError("filter boom")

        manager, listener, report = immediate_listener_with_report("off", where=boom)

        await run_immediate_fire(manager, listener)

        report.assert_not_called()
        assert isinstance(manager.record_predicate_failure, MagicMock)
        manager.record_predicate_failure.assert_called_once()


class TestDecrementTimersActive:
    def test_decrement_from_positive(self) -> None:
        """decrement_timers_active decreases counter by 1."""
        manager = make_manager()
        manager._duration_timers_active = 2
        manager.decrement_timers_active()
        assert manager.duration_timers_active == 1

    def test_decrement_floors_at_zero(self) -> None:
        """decrement_timers_active does not go below zero."""
        manager = make_manager()
        assert manager.duration_timers_active == 0
        manager.decrement_timers_active()
        assert manager.duration_timers_active == 0


class TestStartDurationTimer:
    def test_increments_duration_timers_active(self) -> None:
        """start_duration_timer increments duration_timers_active before timer fires."""
        manager, mock_timer, _executor = arm_duration_timer(remove_listener=make_remove_listener())

        assert manager.duration_timers_active == 1
        mock_timer.start.assert_called_once()

    def test_start_remaining_increments_duration_timers_active(self) -> None:
        """start_duration_timer with override_duration increments duration_timers_active."""
        manager, mock_timer, _executor = arm_remaining_duration_timer()

        assert manager.duration_timers_active == 1
        mock_timer.start.assert_called_once_with(mock_timer.start.call_args[0][0], override_duration=30.0)

    async def test_duration_fire_decrements_timers_active(self) -> None:
        """on_duration_fire closure decrements duration_timers_active in finally block."""
        state = make_state_dict("light.kitchen", "on")
        manager, mock_timer, _executor = arm_duration_timer(state=state)
        assert manager.duration_timers_active == 1

        await fire_mock_timer(mock_timer)

        assert manager.duration_timers_active == 0

    async def test_duration_fire_decrements_on_early_return(self) -> None:
        """on_duration_fire decrements counter even when state_reader returns None (early return)."""
        manager, mock_timer, executor = arm_duration_timer(state=None)
        assert manager.duration_timers_active == 1

        await fire_mock_timer(mock_timer)

        assert manager.duration_timers_active == 0
        executor.execute.assert_not_called()

    async def test_remaining_fire_decrements_timers_active(self) -> None:
        """on_duration_fire decrements counter on an override_duration timer."""
        state = make_state_dict("light.kitchen", "on")
        manager, mock_timer, _executor = arm_remaining_duration_timer(state=state)
        assert manager.duration_timers_active == 1

        await fire_mock_timer(mock_timer)

        assert manager.duration_timers_active == 0


class TestHoldMatches:
    def test_falls_back_to_listener_matches_when_no_hold_predicate(self) -> None:
        """hold_matches falls back to listener.matches() when no hold_predicate is set.

        Listener uses __slots__ so patch.object cannot replace methods — we verify
        behavior indirectly: a predicate on the listener controls the match result.
        """
        manager = make_manager()
        # Predicate that always returns False — listener.matches() delegates to it
        always_false = MagicMock(return_value=False)
        listener = create_listener(
            topic="hass.event.state_changed.light.kitchen",
            entity_id="light.kitchen",
            where=always_false,
        )
        # No hold_predicate — falls back to listener.matches()
        # dup-ignore-start: hold_matches fallback tests share an "assert entity_watch
        # precondition, build a mock event, call hold_matches, assert result" shape, but each
        # proves a different fallback trigger — this one confirms fallback when entity_watch
        # is present but hold_predicate is unset — and needs `event` afterward to assert the
        # underlying where= predicate mock was actually invoked, which a result-only helper
        # would swallow. See also the two other occurrences of this shape below in this class.
        assert listener.entity_watch is not None
        assert listener.entity_watch.hold_predicate is None

        event = MagicMock()
        result = manager.hold_matches(listener, event)

        # listener.matches() called always_false, which returned False
        assert result is False
        always_false.assert_called_once_with(event)
        # dup-ignore-end

    def test_uses_hold_predicate_when_set(self) -> None:
        """hold_matches calls hold_predicate directly when it is set."""
        hold_pred = MagicMock(return_value=False)

        result, event = hold_matches_with_predicate(hold_pred)

        assert result is False
        hold_pred.assert_called_once_with(event)

    def test_hold_matches_returns_true_when_hold_predicate_returns_true(self) -> None:
        """hold_matches returns True when hold_predicate returns True."""
        hold_pred = MagicMock(return_value=True)

        result, _event = hold_matches_with_predicate(hold_pred)

        assert result is True

    def test_raising_hold_predicate_returns_none(self) -> None:
        """hold_matches catches a raising hold_predicate and returns None, a non-match that isn't a near-miss."""

        def bad_pred(_ev: object) -> bool:
            raise ValueError("hold boom")

        result, _event = hold_matches_with_predicate(bad_pred)
        assert result is None

    def test_raising_listener_predicate_in_hold_matches_returns_none(self) -> None:
        """hold_matches catches a raising listener.matches() fallback and returns None."""
        manager = make_manager()

        def bad_pred(_ev: object) -> bool:
            raise RuntimeError("matches boom")

        listener = create_listener(
            topic="hass.event.state_changed.light.kitchen",
            entity_id="light.kitchen",
            duration=5.0,
            where=bad_pred,
        )
        # dup-ignore-start: same "assert precondition, build event, call hold_matches, assert
        # result" shape as the other two occurrences in this class — this one proves fallback to
        # listener.matches() still happens when entity_watch is present but hold_predicate
        # isn't set, and the *listener*-level predicate raises. Forcing this into a shared helper
        # with the "no hold_predicate" and "no entity_watch" cases would need a branch per
        # precondition, hiding the specific invariant each test checks.
        assert listener.entity_watch is not None
        assert listener.entity_watch.hold_predicate is None

        event = MagicMock()
        result = manager.hold_matches(listener, event)
        assert result is None
        # dup-ignore-end

    def test_falls_back_when_no_entity_watch(self) -> None:
        """hold_matches falls back to listener.matches when entity_watch is None.

        Listener uses __slots__ — verify via a listener with a predicate that controls
        the match result.
        """
        manager = make_manager()
        always_true = MagicMock(return_value=True)
        listener = create_listener(topic="test.topic", where=always_true)
        # dup-ignore-start: same "assert precondition, build event, call hold_matches, assert
        # result" shape as the other two occurrences in this class — this one is the only case
        # where entity_watch is entirely absent (no entity_id passed), and needs `event`
        # afterward to assert the where= predicate mock was invoked, same as the first occurrence.
        # No entity_watch (no entity_id passed)
        assert listener.entity_watch is None

        event = MagicMock()
        result = manager.hold_matches(listener, event)

        assert result is True
        always_true.assert_called_once_with(event)
        # dup-ignore-end


class TestCreateCancelListener:
    async def test_inserts_route_and_returns_subscription(self) -> None:
        """create_cancel_listener inserts a route and returns a Subscription."""
        router = Router()
        task_bucket = make_task_bucket()
        manager = make_manager(router=router, task_bucket=task_bucket)
        listener, _mock_timer, _task_bucket = make_listener_with_mock_timer(duration=5.0, task_bucket=task_bucket)

        sub = manager.create_cancel_listener(listener)

        assert isinstance(sub, Subscription)
        assert not hasattr(sub, "registration_task"), "cancel-listener Subscription must not have registration_task"
        # Route inserted into router for the entity's state_changed topic
        entity_topic = "hass.event.state_changed.light.kitchen"
        listeners_in_route = router.get_topic_listeners(entity_topic)
        assert len(listeners_in_route) == 1

    async def test_subscription_cancel_removes_route(self) -> None:
        """Calling sub.cancel() removes the cancel listener from the router."""
        router = Router()
        task_bucket = make_task_bucket()
        manager = make_manager(router=router, task_bucket=task_bucket)
        listener, _mock_timer, _task_bucket = make_listener_with_mock_timer(duration=5.0, task_bucket=task_bucket)

        sub = manager.create_cancel_listener(listener)

        # Verify route is present
        entity_topic = "hass.event.state_changed.light.kitchen"
        assert len(router.get_topic_listeners(entity_topic)) == 1

        # Cancel should remove the route
        sub.cancel()
        assert len(router.get_topic_listeners(entity_topic)) == 0

    def test_cancel_listener_subscription_has_no_registration_task(self) -> None:
        """create_cancel_listener returns a Subscription without registration_task.

        Cancel-listeners bypass DB registration entirely; no registration_task field.
        """
        task_bucket = make_task_bucket()
        manager = make_manager(task_bucket=task_bucket)
        listener, _mock_timer, _task_bucket = make_listener_with_mock_timer(duration=5.0, task_bucket=task_bucket)

        sub = manager.create_cancel_listener(listener)

        assert not hasattr(sub, "registration_task"), "cancel-listener Subscription must not have registration_task"


class TestComputeElapsed:
    def test_attribute_listener_returns_zero(self) -> None:
        """compute_elapsed returns 0.0 for attribute listeners."""
        state = make_state_dict("light.kitchen", "on")
        watch = EntityWatch(entity_id="light.kitchen", duration=60.0, attribute="brightness")
        result = compute_elapsed(cast("HassStateDict", state), watch)
        assert result == 0.0

    def test_missing_last_changed_returns_zero(self) -> None:
        """compute_elapsed returns 0.0 when last_changed is missing from state dict."""
        state: dict[str, Any] = {
            "entity_id": "light.kitchen",
            "state": "on",
            # no last_changed key
        }
        result = compute_elapsed_for(state)
        assert result == 0.0

    def test_non_string_last_changed_returns_zero(self) -> None:
        """compute_elapsed returns 0.0 when last_changed is not a string."""
        state: dict[str, Any] = {
            "entity_id": "light.kitchen",
            "state": "on",
            "last_changed": 12345,  # not a string
        }
        result = compute_elapsed_for(state)
        assert result == 0.0

    def test_none_duration_returns_zero(self) -> None:
        """compute_elapsed returns 0.0 when entity_watch.duration is None."""
        state = make_state_dict("light.kitchen", "on")
        watch = EntityWatch(entity_id="light.kitchen", duration=None)
        result = compute_elapsed(cast("HassStateDict", state), watch)
        assert result == 0.0

    def test_elapsed_clamped_to_duration(self) -> None:
        """compute_elapsed clamps result to [0.0, duration]."""
        # Use a last_changed far in the past (1 hour ago) with duration=60s
        old_time = Clock().now().subtract(hours=1)
        state: dict[str, Any] = {
            "entity_id": "light.kitchen",
            "state": "on",
            "last_changed": old_time.format_iso(),
        }
        result = compute_elapsed_for(state)
        # Should be clamped to the duration value (60.0)
        assert result == 60.0

    def test_elapsed_non_zero_for_recent_change(self) -> None:
        """compute_elapsed returns a positive value for a recent state change."""
        # last_changed 5 seconds ago
        recent_time = Clock().now().subtract(seconds=5)
        state: dict[str, Any] = {
            "entity_id": "light.kitchen",
            "state": "on",
            "last_changed": recent_time.format_iso(),
        }
        result = compute_elapsed_for(state)
        # Should be approximately 5 seconds (within 1s tolerance for test timing)
        assert 4.0 <= result <= 10.0


class TestStripOldState:
    def test_copy_drops_old_state_and_keeps_every_other_field(self) -> None:
        """strip_old_state clears old_state and copies the rest, including websocket_generation and topic."""
        event = create_state_change_event(entity_id="light.kitchen", old_value="off", new_value="on")
        stamp_websocket_generation(event, 7)

        stripped = strip_old_state(event)

        assert isinstance(stripped, RawStateChangeEvent)
        assert stripped is not event
        assert stripped.payload.data.old_state is None
        assert stripped.payload.data.new_state is event.payload.data.new_state
        assert stripped.websocket_generation == 7
        assert stripped.topic == event.topic
        assert stripped.payload.context == event.payload.context
        assert stripped.payload.event_id == event.payload.event_id
        assert event.payload.data.old_state is not None, "the original event must not be mutated"

    def test_event_without_old_state_returned_unchanged(self) -> None:
        """strip_old_state returns the same event when old_state is already None."""
        event = create_state_change_event(entity_id="light.kitchen", old_value=None, new_value="on")
        assert strip_old_state(event) is event


class TestRecheckNearMisses:
    """A failed fire-time recheck is a ``hold_recheck_failed`` or ``hold_entity_missing`` near-miss (spec 151)."""

    def arm(self, state: dict[str, Any] | None, hold_predicate: Any) -> tuple[MagicMock, Any, MagicMock]:
        """Arm a light.kitchen hold whose recheck runs ``hold_predicate``; return (mock_timer, start event, report)."""
        manager = make_manager(state=state)
        listener, mock_timer, _bucket = make_listener_with_mock_timer(hold_predicate=hold_predicate)
        report = MagicMock()
        listener.invoker.report_drop = report
        start_event = make_mock_event()
        manager.start_duration_timer(make_delivery(listener, start_event))
        return mock_timer, start_event, report

    async def test_state_no_longer_matching_reports_the_synthetic_fire_time_event(self) -> None:
        mock_timer, _start_event, report = self.arm(make_state_dict("light.kitchen", "off"), lambda _ev: False)
        await fire_mock_timer(mock_timer)

        kwargs = single_drop_report(report, "hold_recheck_failed", "off")
        assert kwargs == {"filter_index": None, "is_synthetic": True}

    async def test_entity_missing_from_cache_reports_the_start_event(self) -> None:
        mock_timer, start_event, report = self.arm(None, lambda _ev: True)
        await fire_mock_timer(mock_timer)

        report.assert_called_once_with("hold_entity_missing", start_event, filter_index=None, is_synthetic=False)

    async def test_entity_missing_after_an_immediate_hold_reports_the_synthetic_start_event(self) -> None:
        """A hold started by an immediate fire keeps the cached-state event's synthetic origin when it is dropped."""
        manager, listener, report = immediate_listener_with_report("on", duration=60.0)
        assert listener.entity_watch is not None
        mock_timer = MagicMock()
        listener.entity_watch._timer = mock_timer
        await run_immediate_fire(manager, listener)
        manager.state_reader = make_state_reader(None)

        await fire_mock_timer(mock_timer)

        kwargs = single_drop_report(report, "hold_entity_missing", "on")
        assert kwargs.get("is_synthetic") is True
        assert kwargs.get("filter_index") is None

    async def test_raising_recheck_is_not_a_near_miss(self) -> None:
        def boom(_ev: object) -> bool:
            raise ValueError("recheck boom")

        mock_timer, _start_event, report = self.arm(make_state_dict("light.kitchen", "on"), boom)
        await fire_mock_timer(mock_timer)

        report.assert_not_called()
