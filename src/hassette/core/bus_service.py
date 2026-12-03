import asyncio
import time
import traceback
import typing
from collections import defaultdict
from functools import partial
from typing import Any, ClassVar

import uuid_utils
from hassette_wire import BackpressurePolicy, ExecutionStatus, LogLevel

from hassette.bus.delivery import Delivery
from hassette.bus.duration_hold import DurationHoldManager
from hassette.bus.error_context import BusErrorContext
from hassette.bus.listeners import MATCHED, Listener, Subscription
from hassette.bus.router import Router
from hassette.core.database_service import DatabaseService
from hassette.core.duration_hold_adapters import (
    HASS_STATE_CHANGED_EVENT_TYPE,
    compute_elapsed,
    make_synthetic_state_event,
    strip_old_state,
)
from hassette.core.event_filter import EventFilter
from hassette.core.execution_record import ExecutionRecord
from hassette.core.execution_record_builder import summarize_trigger
from hassette.core.listener_miss_recorder import ListenerMissRecorder
from hassette.core.registration import ListenerRegistration
from hassette.core.sync_executor_service import SyncExecutorService
from hassette.event_handling.predicates import summarize_top_level
from hassette.events import AnyEvent, HassPayload, RawStateChangeEvent
from hassette.resources.lifecycle import mark_not_ready, mark_ready
from hassette.resources.service import Service
from hassette.schemas.live_counts import LiveCounts
from hassette.utils.func_utils import describe_predicate
from hassette.utils.hass_utils import split_entity_id, valid_entity_id
from hassette.utils.warn_pacer import WarnPacer

if typing.TYPE_CHECKING:
    from collections.abc import Callable

    from anyio.streams.memory import MemoryObjectReceiveStream

    from hassette import Hassette
    from hassette.core.command_executor import CommandExecutor
    from hassette.events.hass.raw import HassStateDict
    from hassette.resources.base import Resource

_DISPATCH_IDLE_DEFAULT_TIMEOUT = 2.0

# Rate-limit window for the "dispatch saturated" warning so a sustained flood logs once
# per window, not once per blocked dispatch. Mirrors sync_executor_service saturation warns.
_DISPATCH_SATURATION_WARN_RATE_LIMIT_SECS = 30.0


class BusService(Service):
    """EventBus service that handles event dispatching and listener management."""

    depends_on: ClassVar[list[type["Resource"]]] = [DatabaseService, SyncExecutorService]
    required: ClassVar[bool] = True

    stream: "MemoryObjectReceiveStream[AnyEvent]"
    """Stream to receive events from."""

    router: "Router"
    """Router to manage event listeners."""

    _removal_callbacks: "dict[str, Callable[[Listener], None]]"
    """Per-owner callbacks invoked when a listener is removed (via remove_listener or
    remove_listeners_by_owner)."""

    def __init__(
        self,
        hassette: "Hassette",
        *,
        stream: "MemoryObjectReceiveStream[AnyEvent]",
        executor: "CommandExecutor",
        parent: "Resource | None" = None,
    ) -> None:
        super().__init__(hassette, parent=parent)
        self.stream = stream
        self._executor = executor
        self.router = Router()
        # Dispatch tracking for deterministic drain in test harnesses. Idle means both counters are zero.
        self._dispatch_pending: int = 0
        # Events sent into the channel that serve() hasn't finished dispatching. Counted from intake
        # because an event spends several loop turns in transit before it spawns any handler task.
        self._inbound_events: int = 0
        # False once the drain loop has stopped: nothing would ever finish counting a later send.
        # Starts True so events sent before the loop starts are counted, since the loop drains them.
        self._counting_inbound: bool = True
        self._dispatch_idle_event: asyncio.Event = asyncio.Event()
        self._dispatch_idle_event.set()  # starts idle

        # Bound concurrent handler invocations so a fan-out flood can't spawn unbounded tasks.
        # Read once at startup — resizing requires a restart (see LifecycleConfig docstring).
        self._dispatch_semaphore: asyncio.Semaphore = asyncio.Semaphore(
            hassette.config.lifecycle.max_concurrent_dispatches
        )
        self.saturation_warn_pacer = WarnPacer()
        # True only while serve()'s drain loop runs; the bus's own answer to "will anything drain the channel?"
        self._draining: bool = False

        # Pending `Bus.wait_for` calls across every Bus; one awaited inside a handler holds a dispatch slot.
        self.pending_wait_for_count: int = 0
        self._wait_for_warning_threshold = max(1, hassette.config.lifecycle.max_concurrent_dispatches * 4 // 5)

        self._event_filter = EventFilter(
            excluded_domains=hassette.config.bus_excluded_domains,
            excluded_entities=hassette.config.bus_excluded_entities,
            logger=self.logger,
        )

        # Lambda — must remain callable so hot-reload picks up config changes at fire time.
        self._config_resolver: Callable[[], float | None] = lambda: (
            self.hassette.config.lifecycle.event_handler_timeout_seconds
        )

        self._duration_hold = DurationHoldManager(
            executor=self._executor,
            config_resolver=self._config_resolver,
            state_reader=self.read_entity_state,
            remove_listener=self.remove_listener,
            router=self.router,
            task_bucket=self.task_bucket,
            logger=self.logger,
            make_synthetic_event=make_synthetic_state_event,
            compute_elapsed=compute_elapsed,
            # The hold manager evaluates only events it built from the cached state.
            record_predicate_failure=partial(self.record_predicate_failure_safely, is_synthetic=True),
        )

        self._removal_callbacks = {}

        self._miss_recorder = ListenerMissRecorder(hassette)
        """Near-miss rollups for app listeners; each one's reporter is bound in ``add_listener``."""

    @property
    def config_log_level(self) -> LogLevel:
        """Return the configured log level for the bus service (``logging.bus_service``)."""
        return self.hassette.config.logging.bus_service

    def on_dispatch_done(self, _task: asyncio.Task[Any]) -> None:
        """Callback for dispatch task completion — decrements pending counter."""
        if self._dispatch_pending <= 0:
            self.logger.warning("_dispatch_pending underflow detected (was %d); resetting to 0", self._dispatch_pending)
            self._dispatch_pending = 0
            self.set_idle_if_nothing_outstanding()
            return
        self.decrement_dispatch_pending()

    def decrement_dispatch_pending(self) -> None:
        """Decrement the pending-dispatch counter and signal idle when nothing else is outstanding."""
        self._dispatch_pending -= 1
        self.set_idle_if_nothing_outstanding()

    def increment_dispatch_pending(self) -> None:
        """Count one dispatched handler task (or immediate fire) until its done-callback decrements it."""
        self._dispatch_pending += 1
        self._dispatch_idle_event.clear()

    def inbound_event_started(self) -> bool:
        """Count an event ``Hassette.send_event`` is putting into the channel, until ``serve`` dispatches it.

        Counts nothing once the drain loop has stopped, since nothing would ever finish the count. Returns whether
        it counted, so the sender finishes the count only for a send this call counted.
        """
        if not self._counting_inbound:
            return False
        self._inbound_events += 1
        self._dispatch_idle_event.clear()
        return True

    def inbound_event_finished(self) -> None:
        """Stop counting one inbound event: ``serve`` dispatched it, or the send dropped it."""
        # Clamped: a send counted while the drain loop ran can fail after the loop stopped and zeroed the count.
        self._inbound_events = max(0, self._inbound_events - 1)
        self.set_idle_if_nothing_outstanding()

    def set_idle_if_nothing_outstanding(self) -> None:
        """Set the idle event once both counters are zero: no inbound event and no dispatched task."""
        if self._inbound_events == 0 and self._dispatch_pending == 0:
            self._dispatch_idle_event.set()

    def release_dispatch_slot(self, _task: asyncio.Task[Any]) -> None:
        """Release one dispatch slot when a fan-out task finishes (success, error, or cancel).

        Attached only to fan-out tasks, which each acquire exactly one slot. The immediate-fire
        path in ``add_listener`` spawns without acquiring, so it must not get this callback.
        """
        self._dispatch_semaphore.release()

    def warn_dispatch_saturated(self) -> None:
        """Log a rate-limited warning when dispatch is at its concurrency ceiling."""
        if not self.saturation_warn_pacer.allow(_DISPATCH_SATURATION_WARN_RATE_LIMIT_SECS):
            return
        self.logger.warning(
            "Event dispatch saturated: %d concurrent handlers in flight (max_concurrent_dispatches). "
            "Listeners may wait for a slot or drop events per their backpressure policy; "
            "sustained saturation backpressures HA event intake. "
            "Raise lifecycle.max_concurrent_dispatches or speed up slow handlers.",
            self.hassette.config.lifecycle.max_concurrent_dispatches,
        )

    def wait_for_started(self) -> None:
        """Count a pending `Bus.wait_for`, warning once the process-wide total nears the dispatch ceiling."""
        self.pending_wait_for_count += 1
        if self.pending_wait_for_count == self._wait_for_warning_threshold:
            self.logger.warning(
                "%d wait_for calls pending across all apps (max_concurrent_dispatches=%d) — this may indicate a leak; "
                "each wait_for awaited inside an event handler holds a dispatch slot until it resolves or times out",
                self.pending_wait_for_count,
                self.hassette.config.lifecycle.max_concurrent_dispatches,
            )

    def wait_for_finished(self) -> None:
        """Release the count taken by `wait_for_started`."""
        self.pending_wait_for_count -= 1

    async def add_listener(self, listener: "Listener") -> int:
        """Add a listener to the bus.

        Route insertion is synchronous. DB registration is awaited inline before
        returning — the listener's db_id is set and valid on return. For duration
        listeners, wires the timer and delegates cancel listener creation to
        ``DurationHoldManager``. Immediate-fire tasks are tracked in
        ``_dispatch_pending`` so ``await_dispatch_idle`` drains them.

        Returns:
            The db_id assigned to the listener by the database.
        """
        if listener.entity_watch is not None and listener.entity_watch.duration is not None:

            def make_cancel_sub() -> Subscription:
                return self._duration_hold.create_cancel_listener(listener)

            def on_timer_cancel() -> None:
                self._duration_hold.decrement_timers_active()

            listener.entity_watch.attach_timer(
                task_bucket=self.task_bucket,
                owner_id=listener.identity.owner_id,
                create_cancel_sub=make_cancel_sub,
                on_cancel=on_timer_cancel,
                normalize_cancel_event=strip_old_state,
            )

        # Await DB registration inline — db_id is set before route insertion.
        reg = self.build_registration(listener)
        db_id = await self._executor.register_listener(reg)
        listener.mark_registered(db_id)
        listener.invoker.report_drop = self._miss_recorder.reporter_for(listener)

        # Sync: insert route — listener is routable after DB registration.
        self.router.add_route(listener.topic, listener)

        if listener.entity_watch is not None and listener.entity_watch.immediate:
            self.increment_dispatch_pending()
            immediate_task = self.task_bucket.spawn(
                self._duration_hold.immediate_fire_task(listener, listener.entity_watch),
                name="bus:immediate_fire",
            )
            immediate_task.add_done_callback(self.on_dispatch_done)

        return db_id

    def build_registration(self, listener: Listener) -> ListenerRegistration:
        """Build a ``ListenerRegistration`` struct from listener identity and options."""
        registration_source: str | None = listener.identity.registration_source or None
        human_description: str | None = None
        predicate = listener.full_predicate
        if predicate is not None:
            human_description = summarize_top_level(predicate)
        return ListenerRegistration(
            app_key=listener.identity.app_key,
            instance_name=listener.identity.instance_name,
            handler_method=listener.identity.handler_name,
            topic=listener.topic,
            debounce=listener.options.debounce,
            throttle=listener.options.throttle,
            once=listener.options.once,
            predicate_description=describe_predicate(predicate) if predicate else None,
            human_description=human_description,
            source_location=listener.identity.source_location,
            registration_source=registration_source,
            name=listener.identity.name,
            source_tier=listener.identity.source_tier,
            immediate=listener.entity_watch.immediate if listener.entity_watch else False,
            duration=listener.entity_watch.duration if listener.entity_watch else None,
            entity_id=listener.entity_watch.entity_id if listener.entity_watch else None,
            mode=listener.options.mode,
            backpressure=listener.options.backpressure,
        )

    def live_execution_counts(self) -> "dict[int, LiveCounts]":
        """Return a snapshot of live execution counts keyed by listener ``db_id``.

        Reads each active listener's ``ExecutionModeGuard`` and ``HandlerInvoker`` from the
        router. Live and in-memory only — no DB access. Listeners not yet assigned a ``db_id``
        are skipped; the web layer treats a missing entry as ``LiveCounts(0, 0, 0)``. The
        counters reset on guard restart and are never persisted.

        Returns:
            A dict mapping listener ``db_id`` to a :class:`LiveCounts` NamedTuple.
        """
        # No awaits in this method — safe from asyncio mutation races against add_listener /
        # remove_listener (router.owners is only mutated on the event loop). Do not add an await
        # to this loop without adding synchronization, or the snapshot could tear.
        counts: dict[int, LiveCounts] = {}
        for listeners in self.router.owners.values():
            for listener in listeners:
                if listener.db_id is None:
                    continue
                guard = listener.invoker.guard
                counts[listener.db_id] = LiveCounts(
                    suppressed=guard.suppressed,
                    dropped=guard.dropped,
                    backpressure_dropped=listener.invoker.backpressure_dropped,
                )
        return counts

    async def mark_listener_cancelled(self, db_id: int) -> None:
        """Persist durable removal state for a listener by setting ``removed_at`` in the DB.

        Delegates to ``CommandExecutor.mark_listener_cancelled``. Called from the bus cancel
        path (``Subscription.cancel`` → ``Bus.remove_listener``, ``replace``'s cancel-old
        step, or a once-listener firing) so that a replaced or cancelled listener's removal
        is observable in telemetry, mirroring ``SchedulerService.mark_job_removed``.

        Args:
            db_id: The ``id`` of the ``listeners`` row to mark as removed.
        """
        await self._executor.mark_listener_cancelled(db_id)

    def register_removal_callback(self, owner_id: str, callback: "Callable[[Listener], None]") -> None:
        """Register a callback invoked whenever a listener belonging to owner_id is removed.

        If a callback is already registered for owner_id, the new one silently replaces it.
        This handles hot-reload cycles where the old Bus is orphaned without a formal shutdown.

        Args:
            owner_id: The owner whose listener removals should trigger the callback.
            callback: Called with the removed Listener as its single argument.
        """
        self._removal_callbacks[owner_id] = callback

    def deregister_removal_callback(self, owner_id: str) -> None:
        """Remove the removal callback for owner_id, if any.

        No-op when owner_id has no registered callback. Called by Bus.on_shutdown so
        the slot is freed before the Bus is re-initialized (e.g. during a hot-reload cycle).

        Args:
            owner_id: The owner whose callback should be removed.
        """
        self._removal_callbacks.pop(owner_id, None)

    def remove_listener(self, listener: "Listener") -> None:
        """Synchronously cancel and remove a listener from the routing table.

        Fires the per-owner removal callback (if registered) after removal. This closes the
        once-fire gap: the dispatch finally block calls this method directly, bypassing
        Bus.remove_listener, so the callback is the only way to notify the Bus that the
        once-listener's natural key should be released from _registered_listeners.
        """
        listener.cancel()
        self.router.remove_listener_by_id(listener.topic, listener.listener_id)
        self.fire_removal_callback(listener)

    def remove_listeners_by_owner(self, owner: str) -> None:
        """Remove all listeners owned by a specific owner synchronously.

        Fires the per-owner removal callback for each removed listener, mirroring
        SchedulerService.remove_jobs's per-job removal callbacks. On the shutdown path
        Bus.remove_all_listeners pre-clears _registered_listeners first, so the callbacks
        find nothing to pop and skip the removed_at spawn; firing them here keeps this
        method correct for any future caller that removes listeners without that pre-clear.
        """
        removed = self.router.clear_owner(owner)
        for listener in removed:
            listener.cancel()
            self.fire_removal_callback(listener)

    def fire_removal_callback(self, listener: "Listener") -> None:
        """Invoke the per-owner removal callback for listener, if one is registered.

        Singular (one listener per call) by design: the bus fires on each removal as it
        happens, where SchedulerService.fire_removal_callbacks batches a list at the end
        of a bulk operation.
        """
        callback = self._removal_callbacks.get(listener.identity.owner_id)
        if callback is not None:
            callback(listener)

    def get_listeners_by_owner(self, owner: str) -> list["Listener"]:
        """Get all listeners owned by a specific owner."""
        return self.router.get_listeners_by_owner(owner)

    def should_log_event(self, event: "AnyEvent") -> bool:
        """Determine if an event should be logged based on where it came from.

        Events carrying a ``HassPayload`` came from Home Assistant; every other event is Hassette-side,
        including framework events and topics apps publish with ``Bus.emit``.
        """
        if not event.payload:
            return False

        if isinstance(event.payload, HassPayload):
            return self.hassette.config.logging.all_hass_events

        return self.hassette.config.logging.all_hassette_events

    async def dispatch(self, base_topic: str, event: "AnyEvent") -> None:
        """Dispatch an event to all matching listeners for the given topic."""
        if self._event_filter.should_skip(base_topic, event):
            return

        if self.should_log_event(event):
            self.logger.debug("Event: %r", event)

        # Before the fan-out, so handlers read this event's state from self.states. Never raises.
        await self.apply_to_state_cache(event)

        routes = self.expand_topics(base_topic, event)  # ordered: most specific -> least
        chosen = self._match_listeners(routes, event)
        if not chosen:
            return

        deliveries_by_route = self._group_by_route(chosen)

        # loop over routes so we always log in order of specificity
        for route in routes:
            deliveries = deliveries_by_route.get(route)
            if not deliveries:
                continue

            self.logger.debug("Dispatch fanout %s -> %s (%d listener(s))", base_topic, route, len(deliveries))
            for delivery in deliveries:
                await self._spawn_dispatch_task(delivery)

    async def apply_to_state_cache(self, event: "AnyEvent") -> None:
        """Write a Home Assistant ``state_changed`` event to StateProxy's cache before any listener sees it.

        ``dispatch`` awaits this ahead of the fan-out, and the serve loop dispatches one event at a time, so a
        handler reading ``self.states`` sees at least its own event's state. A failed write is logged and the
        event is still dispatched: handlers get the event either way, and the payload carries the new state.
        """
        payload = event.payload
        if not isinstance(payload, HassPayload) or payload.event_type != HASS_STATE_CHANGED_EVENT_TYPE:
            return
        state_proxy = self.hassette.try_state_proxy()
        if state_proxy is None:
            return
        try:
            await state_proxy.apply_state_change(typing.cast("RawStateChangeEvent", event))
        except Exception:
            self.logger.exception("Could not apply state change for %s to the state cache", payload.entity_id)

    def _match_listeners(self, routes: list[str], event: "AnyEvent") -> dict[int, Delivery]:
        """Resolve the listeners that match ``event`` across ``routes``.

        Routes first, then dedupes by "first match wins" because routes are ordered by
        specificity (most specific -> least). A listener that rejects the event, or whose
        predicate raises, is excluded from further routes for this dispatch, so no predicate is
        evaluated twice for one event. A raise is recorded as a failed execution via
        ``_record_predicate_failure``, but the listener itself is not removed from the router.
        A rejection by one of the listener's filters (not its scope) is reported as a ``filter``
        near-miss naming that filter.

        Returns:
            A dict mapping ``listener_id`` to the delivery of ``event`` on the route the listener matched on.
        """
        chosen: dict[int, Delivery] = {}  # listener_id -> delivery on its matched route
        rejected: set[int] = set()  # listener_ids that rejected the event or raised (dedup across routes)

        for route in routes:
            listeners = self.router.get_topic_listeners(route)
            for listener in listeners:
                if listener.listener_id in chosen or listener.listener_id in rejected:
                    continue
                predicate_start = time.time()
                try:
                    result = listener.evaluate(event)
                except Exception as exc:
                    rejected.add(listener.listener_id)
                    self.logger.exception("Predicate raised for %s; skipping this listener", listener)
                    self.record_predicate_failure_safely(
                        listener, route, event, exc, predicate_start, is_synthetic=False
                    )
                    continue
                if result == MATCHED:
                    chosen[listener.listener_id] = Delivery(listener, event, route)
                    continue
                rejected.add(listener.listener_id)
                Delivery(listener, event, route).drop_if_filtered(result)

        return chosen

    def _group_by_route(self, chosen: dict[int, Delivery]) -> dict[str, list[Delivery]]:
        """Group matched deliveries by the route they matched on, for ordered per-route logging."""
        deliveries_by_route: dict[str, list[Delivery]] = defaultdict(list)
        for delivery in chosen.values():
            deliveries_by_route[delivery.topic].append(delivery)
        return deliveries_by_route

    async def _spawn_dispatch_task(self, delivery: Delivery) -> None:
        """Acquire a dispatch slot for ``delivery`` and spawn its handler task.

        Honors the listener's backpressure policy when the dispatch semaphore is saturated,
        and unwinds slot/pending bookkeeping by hand if the spawn itself fails.
        """
        # Acquire a slot before spawning so the fan-out can't outrun handler capacity.
        # A blocked acquire stalls the dispatch loop -> serve loop -> inbound channel,
        # propagating backpressure to the WS reader. locked() exactly predicts a blocking
        # acquire here: no await separates the two, so no other task changes the count between.
        listener = delivery.listener
        if self._dispatch_semaphore.locked():
            # Keep this call before the `await acquire()` below: the BLOCK-path test
            # `test_block_listener_blocks_then_runs_under_saturation` hooks
            # `warn_dispatch_saturated` as a deterministic signal that dispatch has reached
            # the block. Moving it after the acquire would make that test pass vacuously.
            self.warn_dispatch_saturated()
            if listener.options.backpressure is BackpressurePolicy.DROP_NEWEST:
                # Single writer: this loop, on the event loop, NO await between locked() and
                # the increment — the same no-await window that makes the saturation check
                # race-free. Do not insert an await (e.g. metrics emit) between them.
                listener.invoker.backpressure_dropped += 1
                self.logger.debug(
                    "backpressure drop_newest: skipping event for %s",
                    listener.identity.name or listener.identity.handler_short_name,
                )
                delivery.drop("backpressure")
                return  # no acquire, no spawn, no pending/idle bookkeeping
        await self._dispatch_semaphore.acquire()

        self.increment_dispatch_pending()
        try:
            task = self.task_bucket.spawn(self._dispatch(delivery), name="bus:dispatch_listener")
        except BaseException:
            # Spawn failed: no task runs, so no done-callback fires. Release the slot and
            # unwind the pending bookkeeping by hand.
            self._dispatch_semaphore.release()
            self.decrement_dispatch_pending()
            raise
        # Release the slot before decrementing pending so a newly-unblocked waiter sees
        # a consistent state (slot free, pending still counts the completing task).
        task.add_done_callback(self.release_dispatch_slot)
        task.add_done_callback(self.on_dispatch_done)

    def expand_topics(self, topic: str, event: AnyEvent) -> list[str]:
        """Return the topics an event is routed under, most specific first.

        A Home Assistant ``state_changed`` event with a valid entity ID expands to the
        entity topic, the domain wildcard topic, and the base topic. Any other event
        returns ``[topic]`` unchanged.
        """
        payload = event.payload
        if not isinstance(payload, HassPayload):
            return [topic]

        if payload.event_type != HASS_STATE_CHANGED_EVENT_TYPE:
            return [topic]

        entity_id = payload.entity_id
        if not valid_entity_id(entity_id):
            self.logger.debug("Cannot expand topics for invalid entity_id: %r", entity_id)
            return [topic]

        domain, _ = split_entity_id(entity_id)
        return [
            f"{topic}.{entity_id}",  # hass.event.state_changed.light.office
            f"{topic}.{domain}.*",  # hass.event.state_changed.light.*
            topic,  # hass.event.state_changed
        ]

    def read_entity_state(self, entity_id: str) -> "HassStateDict | None":
        """Read entity state from StateProxy; returns None when StateProxy or the entity is unavailable."""
        state_proxy = self.hassette.try_state_proxy()
        if state_proxy is None:
            self.logger.debug("read_entity_state: StateProxy not available for entity %s, skipping", entity_id)
            return None
        current_state = state_proxy.states.get(entity_id)
        if current_state is None:
            self.logger.debug("read_entity_state: entity %s not found in StateProxy, skipping", entity_id)
            return None
        return current_state

    @property
    def duration_timers_active(self) -> int:
        """Number of currently active duration timers."""
        return self._duration_hold.duration_timers_active

    def record_predicate_failure_safely(
        self,
        listener: "Listener",
        topic: str,
        event: "AnyEvent",
        exc: Exception,
        start_ts: float,
        *,
        is_synthetic: bool,
    ) -> None:
        """Call ``_record_predicate_failure``, logging (not raising) if recording itself fails.

        Shared by main dispatch and the duration-hold paths so a broken recorder can never
        crash a dispatch loop or a spawned timer task.
        """
        try:
            self._record_predicate_failure(listener, topic, event, exc, start_ts, is_synthetic=is_synthetic)
        except Exception:
            self.logger.exception("Failed to record predicate failure for %s", listener)

    def _record_predicate_failure(
        self,
        listener: "Listener",
        topic: str,
        event: "AnyEvent",
        exc: Exception,
        start_ts: float,
        *,
        is_synthetic: bool,
    ) -> None:
        """Record a raising predicate as a failed execution and route to error handlers.

        Mirrors SchedulerService._record_predicate_failure: the handler never ran, so this
        bypasses CommandExecutor._execute() — but the outcome is an 'error' record so a broken
        predicate is visible in telemetry. The per-listener on_error handler (or the app-level
        fallback) is invoked with a BusErrorContext.

        Args:
            listener: The listener whose predicate raised.
            topic: The topic (route) the listener matched on.
            event: The event being dispatched when the predicate raised.
            exc: The exception the predicate raised.
            start_ts: Unix timestamp when predicate evaluation began.
            is_synthetic: True when ``event`` was built from the cached state (immediate fire or the
                duration fire-time recheck), so the row is labelled ``HASSETTE_SYNTHETIC``.
        """
        session_id = self.hassette.try_session_id()

        traceback_str = "".join(traceback.format_exception(exc))
        execution_id = str(uuid_utils.uuid7())
        record = ExecutionRecord(
            kind="handler",
            listener_id=listener.db_id,
            session_id=session_id,
            execution_start_ts=start_ts,
            duration_ms=(time.time() - start_ts) * 1000,
            status=ExecutionStatus.ERROR,
            error_type=type(exc).__name__,
            error_message=str(exc),
            error_traceback=traceback_str,
            app_key=listener.identity.app_key,
            source_tier=listener.identity.source_tier,
            execution_id=execution_id,
            **summarize_trigger(event, listener, is_synthetic=is_synthetic),
        )
        self._executor.enqueue_record(record)

        resolver = listener.invoker.app_error_handler_resolver
        app_level_error_handler = resolver() if resolver is not None else None
        error_handler = listener.invoker.error_handler or app_level_error_handler
        if error_handler is not None:
            ctx = BusErrorContext(
                exception=exc,
                traceback=traceback_str,
                execution_id=execution_id,
                topic=topic,
                listener_name=repr(listener),
                event=event,
            )
            self.task_bucket.spawn(
                self._executor.invoke_error_handler(error_handler, ctx),
                name="bus:predicate_error_handler",
            )

    async def _dispatch(self, delivery: Delivery) -> None:
        """Dispatch a delivery to its listener.

        Duration listeners delegate to ``DurationHoldManager.start_duration_timer``, which re-verifies the
        current state at fire time but dispatches this delivery, so the handler receives the event that started
        the hold. Non-duration listeners dispatch inline with ``once`` removal in a ``finally`` block.
        """
        listener = delivery.listener
        if listener.entity_watch is not None and listener.entity_watch.duration is not None:
            if listener.is_cancelled:
                return

            self._duration_hold.start_duration_timer(delivery)
            return

        try:
            await listener.invoker.dispatch(delivery, self._executor, self._config_resolver)
        finally:
            if listener.options.once:
                self.remove_listener(listener)

    async def before_initialize(self) -> None:
        """Wait for Hassette's ready event before the bus service initializes."""
        await self.hassette.ready_event.wait()

    async def on_initialize(self) -> None:
        """Start the near-miss flush loop."""
        self._miss_recorder.start(self.task_bucket)

    async def on_shutdown(self) -> None:
        """Write the near-misses accrued since the last flush.

        Waits for in-flight dispatches first so their drops are counted, then stops the flush loop and awaits its
        last flush; this hook's own shutdown bound caps that wait. The loop gets its own stop event rather than
        waiting on this service's shutdown event, which is set before dispatch drains. ``ListenerMissRecorder.stop``
        flushes directly only when no loop is running, so the two never overlap.
        ``DatabaseService`` shuts down after this service (a dependency shuts down after its dependents),
        so the write queue is still live here.
        """
        try:
            await self.await_dispatch_idle()
        except TimeoutError:
            self.logger.debug("Dispatches still pending at shutdown; flushing the near-misses recorded so far")
        await self._miss_recorder.stop()

    @property
    def is_dispatch_idle(self) -> bool:
        """Whether no event is in transit to ``serve`` and no dispatched handler task is pending."""
        return self._dispatch_idle_event.is_set()

    @property
    def dispatch_pending_count(self) -> int:
        """Number of dispatched handler tasks that have not yet completed."""
        return self._dispatch_pending

    async def await_dispatch_idle(self, *, timeout: float = _DISPATCH_IDLE_DEFAULT_TIMEOUT) -> None:
        """Wait until every sent event is dispatched and every dispatched handler task has completed.

        Events count from ``Hassette.send_event``, so one still in transit through the channel keeps
        the bus busy. Duration timer callbacks are NOT tracked here.

        Raises:
            TimeoutError: If events or dispatch tasks are still outstanding after ``timeout``.
        """
        try:
            await asyncio.wait_for(self._dispatch_idle_event.wait(), timeout=timeout)
        except TimeoutError:
            raise TimeoutError(
                f"BusService dispatch did not go idle within {timeout}s "
                f"({self._inbound_events} events in transit, {self._dispatch_pending} dispatch tasks still pending)"
            ) from None

    async def serve(self) -> None:
        """Worker loop that processes events from the stream.

        Every exit closes the event streams before the serve wrapper reports (spec 134 D9): once this
        loop ends nothing can ever deliver another event, so a later send is dropped instead of waiting
        on a channel nothing drains.
        """
        try:
            async with self.stream:
                mark_ready(self, reason="Stream opened")
                self._draining = True
                self._counting_inbound = True
                async for event in self.stream:
                    if self.shutdown_event.is_set():
                        active_timers = self._duration_hold.duration_timers_active
                        if active_timers > 0:
                            self.logger.info(
                                "Shutdown: %d active duration timer(s) will be cancelled",
                                active_timers,
                            )
                        self.logger.debug("Hassette is shutting down, exiting bus loop")
                        mark_not_ready(self, reason="Hassette is shutting down")
                        break
                    try:
                        await self.dispatch(str(event.topic), event)
                    except Exception as exc:
                        self.logger.exception("Error processing event: %s", exc)
                    finally:
                        self.inbound_event_finished()
        finally:
            self._draining = False
            # Events still in the channel will never be dispatched now, so stop waiting for them.
            self._counting_inbound = False
            self._inbound_events = 0
            self.set_idle_if_nothing_outstanding()
            if not self.stop_requested():
                self.logger.warning("Event bus stopped unexpectedly; event sends are dropped from now on")
            await self.close_event_streams()

    async def close_streams_unless_draining(self) -> None:
        """Close the event streams if this bus's drain loop isn't running, for failed startup (spec 134 D9).

        A bus that never entered its loop, or already left it, will never drain the channel again.
        """
        if self._draining:
            return
        self.logger.debug("Event bus is not draining; closing the event channel before teardown")
        await self.close_event_streams()

    async def close_event_streams(self) -> None:
        """Close this bus's receive clone and the channel's own streams, waking every blocked sender.

        It lives on the bus rather than on ``EventStreamService`` because a sender blocked on a full
        channel is released only once every receive stream is closed, and only the bus holds this
        clone. From then on every send is dropped, the shutdown's own status events included. anyio's
        memory-stream closes complete without yielding, so this runs to completion on a cancelled task.
        Idempotent.
        """
        self.stream.close()
        await self.hassette.event_stream_service.close_streams()
