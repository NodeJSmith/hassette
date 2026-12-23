import asyncio
import time
import traceback
import typing
from collections import defaultdict
from typing import Any, ClassVar

import uuid_utils
from hassette_wire import BackpressurePolicy, ExecutionStatus, LogLevel

from hassette.bus.bus_timer import WaitingTimer
from hassette.bus.delivery import Delivery
from hassette.bus.duration_hold import DurationHoldManager
from hassette.bus.error_context import BusErrorContext
from hassette.bus.listeners import MATCHED, Listener, Subscription
from hassette.bus.router import Router
from hassette.core.command_executor import CommandExecutor
from hassette.core.database_service import DatabaseService
from hassette.core.dispatch_tracker import DISPATCH_IDLE_DEFAULT_TIMEOUT, DispatchTracker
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
from hassette.core.registration_ids import require_storable_key
from hassette.core.sync_executor_service import SyncExecutorService
from hassette.event_handling.predicates import summarize_top_level
from hassette.events import AnyEvent, HassPayload, RawStateChangeEvent
from hassette.resources.lifecycle import mark_not_ready, mark_ready
from hassette.resources.service import Service
from hassette.schemas.live_counts import LiveCounts
from hassette.task_bucket.task_bucket import bucket_owner
from hassette.utils.exception_utils import exception_message
from hassette.utils.func_utils import describe_predicate
from hassette.utils.hass_utils import split_entity_id, valid_entity_id
from hassette.utils.warn_pacer import WarnPacer

if typing.TYPE_CHECKING:
    from collections.abc import Callable

    from hassette import Hassette
    from hassette.bus import Bus
    from hassette.events.hass.raw import HassStateDict
    from hassette.resources.base import Resource


# Rate-limit window for the "dispatch saturated" warning so a sustained flood logs once
# per window, not once per blocked dispatch. Mirrors sync_executor_service saturation warns.
_DISPATCH_SATURATION_WARN_RATE_LIMIT_SECS = 30.0


class BusService(Service):
    """EventBus service that handles event dispatching and listener management."""

    depends_on: ClassVar[list[type["Resource"]]] = [DatabaseService, SyncExecutorService, CommandExecutor]
    """``CommandExecutor`` is a start need: listeners register through its running write loop. It stops after this
    service through the root's foundation stage."""
    required: ClassVar[bool] = True

    router: "Router"
    """Router to manage event listeners."""

    def __init__(
        self,
        hassette: "Hassette",
        *,
        executor: "CommandExecutor",
        parent: "Resource | None" = None,
    ) -> None:
        super().__init__(hassette, parent=parent)
        self._executor = executor
        self.router = Router()
        # Dispatch tracking for deterministic drain in test harnesses.
        self.dispatch_tracker = DispatchTracker(self.logger)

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
            logger=self.logger,
            make_synthetic_event=make_synthetic_state_event,
            compute_elapsed=compute_elapsed,
            record_predicate_failure=self.record_predicate_failure_safely,
        )

        self._miss_recorder = ListenerMissRecorder(hassette)
        """Near-miss rollups for app listeners; each one's reporter is bound in ``add_listener``."""

    @property
    def config_log_level(self) -> LogLevel:
        """Return the configured log level for the bus service (``logging.bus_service``)."""
        return self.hassette.config.logging.bus_service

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

    def add_listener(self, listener: "Listener", registration: ListenerRegistration) -> None:
        """Add a listener to the bus, synchronously.

        ``registration`` is ``build_registration(listener)``, built by the caller before it changed any state. The
        listener gets its db_id and is routable on return; its row write is queued in issue order
        (``CommandExecutor.register_listener``). For duration listeners, wires the timer and delegates cancel listener
        creation to ``DurationHoldManager``. Everything the listener runs later (its hold, its immediate fire) runs
        in its own bucket, so it stops with its owner. Immediate-fire tasks and fired debounces and holds are
        counted in ``dispatch_tracker`` so ``await_dispatch_idle`` drains them.
        """
        if listener.entity_watch is not None and listener.entity_watch.duration is not None:

            def make_cancel_sub() -> Subscription:
                return self._duration_hold.create_cancel_listener(listener)

            listener.entity_watch.attach_timer(
                task_bucket=listener.invoker.task_bucket,
                clock=self.hassette.clock,
                create_cancel_sub=make_cancel_sub,
                normalize_cancel_event=strip_old_state,
            )

        if listener.bus_timer is not None:
            listener.bus_timer.tracker = self.dispatch_tracker

        listener.mark_registered(self._executor.register_listener(registration))
        listener.invoker.report_drop = self._miss_recorder.reporter_for(listener)
        self.router.add_route(listener.topic, listener)

        if listener.entity_watch is not None and listener.entity_watch.immediate:
            self.dispatch_tracker.task_started()
            immediate_task = listener.invoker.task_bucket.spawn(
                self._duration_hold.immediate_fire_task(listener, listener.entity_watch),
                name="bus:immediate_fire",
            )
            immediate_task.add_done_callback(self.dispatch_tracker.on_task_done)

    def build_registration(self, listener: Listener) -> ListenerRegistration:
        """Build a ``ListenerRegistration`` struct from listener identity and options.

        Runs user-extensible predicate descriptions and checks the stored instance name, so it raises before a
        registration changes any state.
        """
        registration_source: str | None = listener.identity.registration_source or None
        human_description: str | None = None
        predicate = listener.full_predicate
        if predicate is not None:
            human_description = summarize_top_level(predicate)
        registration = ListenerRegistration(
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
        require_storable_key(registration)
        return registration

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
        for listener in self.all_listeners():
            if listener.db_id is None:
                continue
            guard = listener.invoker.guard
            counts[listener.db_id] = LiveCounts(
                suppressed=guard.suppressed,
                dropped=guard.dropped,
                backpressure_dropped=listener.invoker.backpressure_dropped,
            )
        return counts

    def mark_listener_cancelled(self, db_id: int) -> None:
        """Persist durable removal state for a listener by setting ``removed_at`` in the DB.

        Delegates to ``CommandExecutor.mark_listener_cancelled``, which queues the write in issue order. Called from
        the bus cancel path (``Subscription.cancel`` → ``Bus.remove_listener``, or a once-listener firing) so that a
        cancelled listener's removal is observable in telemetry, mirroring ``SchedulerService.mark_job_removed``. A
        replaced listener gets no such write: the replacement's upsert reuses its row.

        Args:
            db_id: The ``id`` of the ``listeners`` row to mark as removed.
        """
        self._executor.mark_listener_cancelled(db_id)

    def remove_listener(self, listener: "Listener") -> None:
        """Synchronously cancel and remove a listener from the routing table, then notify its owner.

        The notice is ``Listener.notify_removed``; the dispatch finally block's once-fire removal reaches the Bus
        only through it (see ``Bus._on_listener_removed``).
        """
        listener.cancel()
        self.router.remove_listener_by_id(listener.topic, listener.listener_id)
        listener.notify_removed()

    def remove_listeners_by_owner(self, owner: str) -> None:
        """Remove all listeners owned by a specific owner synchronously, notifying each one's owner.

        On the shutdown path Bus.remove_all_listeners pre-clears _registered_listeners first, so the callbacks
        find nothing to pop and queue no removed_at write.
        """
        removed = self.router.clear_owner(owner)
        for listener in removed:
            listener.cancel()
            listener.notify_removed()

    def get_listeners_by_owner(self, owner: str) -> list["Listener"]:
        """Get all listeners owned by a specific owner."""
        return self.router.get_listeners_by_owner(owner)

    def all_listeners(self) -> list["Listener"]:
        """Every registered listener, on every bus."""
        return [listener for owned in self.router.owners.values() for listener in owned]

    def waiting_timers(self, bus: "Bus | None" = None) -> list[WaitingTimer]:
        """The debounces and holds that haven't fired yet, on ``bus`` or, without one, on every bus.

        The test harness steps its clock by these.
        """
        listeners = self.all_listeners() if bus is None else self.get_listeners_by_owner(bus.owner_id)
        return [timer for listener in listeners if (timer := listener.waiting_timer) is not None]

    def running_work(self, bus: "Bus | None" = None) -> list[asyncio.Task[Any]]:
        """The bus work running for ``bus``'s owner or, without one, for every owner with a listener, listed by task.

        The test harness's drain waits for one bus's, and its advance names every bus's when a wait runs long.
        Without ``bus``, buckets are found through registered listeners, so a bus with none left is not covered.

        That is handlers, error handlers, immediate fires, fired debounces and holds, and any task one of those
        started with ``asyncio.create_task`` and left running. A wait that was just cancelled is listed until its task
        ends, one loop turn later. A handler's dispatch task isn't included: it runs in this
        service's own bucket and is counted by ``dispatch_tracker``.
        """
        waiting = {timer.task for timer in self.waiting_timers(bus)}
        buckets = (
            {listener.invoker.task_bucket for listener in self.all_listeners()} if bus is None else {bus.task_bucket}
        )
        return [task for bucket in buckets for task in bucket.pending_tasks() if task not in waiting]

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
        try:
            await self.hassette.state_proxy.apply_state_change(typing.cast("RawStateChangeEvent", event))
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

        self.dispatch_tracker.task_started()
        try:
            task = self.task_bucket.spawn(self._dispatch(delivery), name="bus:dispatch_listener")
        except BaseException:
            # Spawn failed: no task runs, so no done-callback fires. Release the slot and
            # unwind the pending bookkeeping by hand.
            self._dispatch_semaphore.release()
            self.dispatch_tracker.task_finished()
            raise
        # Release the slot before decrementing pending so a newly-unblocked waiter sees
        # a consistent state (slot free, pending still counts the completing task).
        task.add_done_callback(self.release_dispatch_slot)
        task.add_done_callback(self.dispatch_tracker.on_task_done)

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
        """Read entity state from StateProxy; returns None when the entity isn't in the cache."""
        current_state = self.hassette.state_proxy.states.get(entity_id)
        if current_state is None:
            self.logger.debug("read_entity_state: entity %s not found in StateProxy, skipping", entity_id)
            return None
        return current_state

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
        """Call ``_record_predicate_failure``, then report the raising predicate with the listener's owner.

        Shared by main dispatch and the duration-hold paths. The routing note is added after recording, so
        the telemetry row's message is the predicate's own. A failure of the recording itself is reported
        with this service as owner, never raised, so a broken recorder can never crash a dispatch loop or a
        spawned timer task.
        """
        try:
            self._record_predicate_failure(listener, topic, event, exc, start_ts, is_synthetic=is_synthetic)
        except Exception as record_exc:
            self.hassette.report_failure(self, record_exc)
        self.hassette.report_failure(
            bucket_owner(listener.invoker.task_bucket),
            exc,
            note=f"raised by the predicate of {listener!r}; the listener was skipped",
        )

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
            error_message=exception_message(exc),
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
            self._executor.spawn_error_handler(
                error_handler, ctx, listener.invoker.task_bucket, name="bus:predicate_error_handler"
            )

    async def _dispatch(self, delivery: Delivery) -> None:
        """Dispatch a delivery to its listener.

        Duration listeners delegate to ``DurationHoldManager.start_duration_timer``, which re-verifies the
        current state at fire time but dispatches this delivery, so the handler receives the event that started
        the hold. Non-duration listeners dispatch inline with ``once`` removal in a ``finally`` block.
        """
        listener = delivery.listener
        if listener.entity_watch is not None and listener.entity_watch.duration is not None:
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

        Waits for in-flight dispatches, fired debounces and fired holds first so their drops are counted, then stops
        the flush loop and awaits its last flush; this hook's own shutdown bound caps that wait. The loop gets its own
        stop event rather than waiting on this service's shutdown event, which is set before dispatch drains.
        ``ListenerMissRecorder.stop`` flushes directly only when no loop is running, so the two never overlap.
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
        return self.dispatch_tracker.is_idle

    @property
    def dispatch_inbound_count(self) -> int:
        """Number of sent events that ``serve`` has not yet dispatched."""
        return self.dispatch_tracker.inbound_events

    @property
    def dispatch_pending_count(self) -> int:
        """Number of handler tasks, immediate fires, and fired debounces and holds that have not yet completed."""
        return self.dispatch_tracker.pending_tasks

    async def await_dispatch_idle(self, *, timeout: float | None = DISPATCH_IDLE_DEFAULT_TIMEOUT) -> None:
        """Wait until every sent event is dispatched and every dispatched handler task has completed.

        Events count from ``Hassette.send_event``, so one still in transit through the channel keeps
        the bus busy. A waiting debounce or hold doesn't; one that has fired does until its run ends.
        ``timeout=None`` waits without a limit.

        Raises:
            TimeoutError: If events or dispatch tasks are still outstanding after ``timeout``.
        """
        await self.dispatch_tracker.wait_idle(timeout=timeout)

    async def serve(self) -> None:
        """Worker loop that processes events from the stream.

        Every exit closes the event streams before the serve wrapper reports (spec 134 D9): once this
        loop ends nothing can ever deliver another event, so a later send is dropped instead of waiting
        on a channel nothing drains.

        The receive clone exists only while this loop runs: it is taken here, with no yielding await
        before ``_draining`` is set, so a bus that never reached its loop has no clone to close.
        """
        try:
            async with self.hassette.event_stream_service.receive_stream.clone() as stream:
                mark_ready(self, reason="Stream opened")
                self._draining = True
                self.dispatch_tracker.drain_started()
                async for event in stream:
                    owns_count = self.dispatch_tracker.claim_inbound(event)
                    if self.shutdown_event.is_set():
                        active_timers = sum(timer.kind == "hold" for timer in self.waiting_timers())
                        if active_timers > 0:
                            self.logger.info(
                                "Shutdown: %d active duration timer(s) will be cancelled",
                                active_timers,
                            )
                        self.logger.debug("Hassette is shutting down, exiting bus loop")
                        mark_not_ready(self, reason="Hassette is shutting down")
                        # Claimed but never finished: drain_stopped() below zeroes the count.
                        break
                    try:
                        await self.dispatch(str(event.topic), event)
                    except Exception as exc:
                        self.hassette.report_failure(self, exc)
                    finally:
                        if owns_count:
                            self.dispatch_tracker.inbound_finished()
        finally:
            self._draining = False
            # Events still in the channel will never be dispatched now.
            self.dispatch_tracker.drain_stopped()
            if not self.stop_requested():
                self.logger.warning("Event bus stopped unexpectedly; event sends are dropped from now on")
            # Nothing will drain the channel again, so end it: later sends are dropped instead of blocking.
            await self.hassette.event_stream_service.close_streams()

    async def close_streams_unless_draining(self) -> None:
        """Close the event streams if this bus's drain loop isn't running, for failed startup (spec 134 D9).

        A bus that never entered its loop, or already left it, will never drain the channel again.
        """
        if self._draining:
            return
        self.logger.debug("Event bus is not draining; closing the event channel before teardown")
        # Nothing will dispatch what was sent before the loop, so those events stop counting too.
        self.dispatch_tracker.drain_stopped()
        await self.hassette.event_stream_service.close_streams()
