import asyncio
import copy
from collections.abc import Generator
from enum import StrEnum, auto
from itertools import count
from typing import TYPE_CHECKING, Any, ClassVar, cast

from fair_async_rlock import FairAsyncRLock
from hassette_wire import LogLevel
from whenever import Instant

from hassette.core.api_resource import ApiResource
from hassette.core.failure_report import report_when_done
from hassette.core.scheduler_service import SchedulerService
from hassette.core.state_proxy_sync import (
    ActiveSynchronization,
    JournalOperation,
    StateCacheFreshness,
    StateSynchronizationStatus,
    cancel_retry_task,
    cancel_retry_task_locked_if_superseded,
    handle_synchronization_failure,
)
from hassette.events import RawStateChangeEvent
from hassette.exceptions import ResourceNotReadyError
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_not_ready, mark_ready
from hassette.scheduler import Job, Scheduler
from hassette.utils.hass_utils import extract_domain
from hassette.utils.service_utils import cancel_and_drain

if TYPE_CHECKING:
    from hassette import Hassette
    from hassette.events import HassStateDict


class WriteReplyOutcome(StrEnum):
    """What ``StateProxy.store_write_reply`` did with a write's reply. Skips are checked in the order listed."""

    STORED = auto()
    """Stored: the cache now holds a copy of the reply."""
    MALFORMED = auto()
    """Skipped: the reply isn't a state dict, or carries no parsable ``last_updated`` to order it by."""
    NOT_FRESH = auto()
    """Skipped: the cache isn't FRESH, so the next synchronization owns the entry."""
    NOT_NEWER = auto()
    """Skipped: the cached entry's ``last_updated`` is the same as the reply's or newer."""


class StateProxy(Resource):
    """In-memory cache of Home Assistant entity state, kept in sync via the WebSocket connection.

    ``StateProxy`` is both a read-through cache (``get_state``, ``get_domain_states``,
    ``yield_domain_states``, etc.) and the coordinator that keeps that cache synchronized with Home
    Assistant across connects, disconnects, and reconnects. Synchronization is
    connection-generation-aware: each WebSocket reconnect gets a new generation from
    ``WebsocketService``, and any state-changed event or synchronization result tagged with a
    stale generation is rejected instead of corrupting the cache with data from a superseded
    connection.

    A full synchronization pass (``_run_synchronization``) fetches every entity's current state
    via ``Api.get_states_raw()`` and replays a per-generation journal of state-changed events
    observed while that fetch was in flight (``JournalOperation`` / ``ActiveSynchronization``),
    so no update racing the bulk fetch is lost. On failure it retries with exponential backoff
    (``schedule_retry`` / ``compute_retry_delay`` in ``state_proxy_sync``) unless the poll job
    is installed, in which case the next scheduled poll (``load_cache``) is left to converge instead.

    Its own ``Resource`` readiness means only "the synchronization coordinator is wired" — not
    that Home Assistant data is usable yet. ``has_initial_state_capability()`` /
    ``wait_initial_state_capability()`` is a separate, one-way latch that
    ``AppBootstrapCoordinator`` waits on before releasing app bootstrap: it opens only once the
    first full synchronization for a connected generation has committed, and never closes again
    on a later disconnect (see ``StateCacheFreshness`` — a later loss of connection marks the
    cache ``STALE`` rather than ``UNAVAILABLE``, preserving stale reads for already-running apps).
    """

    depends_on: ClassVar[list[type[Resource]]] = [ApiResource, SchedulerService]

    states: dict[str, "HassStateDict"]
    lock: FairAsyncRLock
    scheduler: Scheduler
    accepting_state_changes: bool
    """True while ``apply_state_change`` writes to the cache: from ``start_event_intake`` until shutdown."""
    poll_job: "Job | None"

    def __init__(self, hassette: "Hassette", *, parent: Resource | None = None) -> None:
        """Initialize the state cache and synchronization bookkeeping.

        Args:
            hassette: The owning ``Hassette`` instance.
            parent: The parent resource, if any.
        """
        super().__init__(hassette, parent=parent)
        self.states = {}
        self.lock = FairAsyncRLock()
        self.scheduler = self.add_child(Scheduler)
        self.accepting_state_changes = False
        self.poll_job = None
        self._synchronization_status = StateSynchronizationStatus.IDLE
        self._cache_freshness = StateCacheFreshness.UNAVAILABLE
        self._maintained_generation: int | None = None
        self._initial_state_capability_event = asyncio.Event()
        self._sync_control_lock = asyncio.Lock()
        self._sync_task: asyncio.Task[None] | None = None
        self._sync_generation: int | None = None
        self._active_sync: ActiveSynchronization | None = None
        self._pending_reconnect_generation: int | None = None
        self._request_ids = count(1)
        self._bootstrap_task: asyncio.Task[None] | None = None
        self._retry_task: asyncio.Task[None] | None = None
        self._retry_generation: int | None = None
        self._retry_attempt = 0
        # Bounds ERROR-level traceback logging during an extended connected-but-failing outage:
        # only the first failure per generation logs a full traceback, repeats downgrade to WARNING.
        self._last_logged_sync_failure_generation: int | None = None

    @property
    def config_log_level(self) -> LogLevel:
        """Configured log level for the state proxy (``hassette.config.logging.state_proxy``)."""
        return self.hassette.config.logging.state_proxy

    @property
    def synchronization_status(self) -> StateSynchronizationStatus:
        """The kind of state synchronization work, if any, currently in flight."""
        return self._synchronization_status

    @property
    def cache_freshness(self) -> StateCacheFreshness:
        """Freshness of the published state cache. See ``StateCacheFreshness``."""
        return self._cache_freshness

    @property
    def has_cache_entries(self) -> bool:
        """True if the state cache holds at least one entity."""
        return bool(self.states)

    @property
    def maintained_generation(self) -> int | None:
        """The connection generation the current cache contents were last synchronized against.

        None if no synchronization has committed yet.
        """
        return self._maintained_generation

    def has_initial_state_capability(self) -> bool:
        """Return whether the initial-state capability latch has opened.

        True once the first full synchronization for a connected generation has committed at
        least once. Never reverts to False afterward, even across later disconnects — see the
        class docstring for how this differs from ``cache_freshness``.
        """
        return self._initial_state_capability_event.is_set()

    async def wait_initial_state_capability(self, *, timeout: float | None = None) -> bool:
        """Wait for the initial-state capability latch to open.

        Args:
            timeout: Maximum time to wait, in seconds. None waits indefinitely.

        Returns:
            True if the capability is already, or becomes, available before the timeout; False
            if the wait timed out.
        """
        if self._initial_state_capability_event.is_set():
            return True
        try:
            await asyncio.wait_for(self._initial_state_capability_event.wait(), timeout=timeout)
        except TimeoutError:
            return False
        return self._initial_state_capability_event.is_set()

    async def on_initialize(self) -> None:
        """Wire the synchronization coordinator and start the background bootstrap sync.

        ``ApiResource`` and ``SchedulerService`` are guaranteed ready by ``depends_on`` auto-wait.
        ``BusService`` is deliberately not a dependency: StateProxy doesn't use the bus, the bus calls
        ``apply_state_change``, which does nothing until ``start_event_intake`` runs here. Starts that
        intake and the websocket connect/disconnect observers, installs the periodic poll job, then
        marks this resource ready and spawns the initial synchronization in the background.
        Resource readiness here means only "wired," not that Home Assistant data is available
        yet — see ``has_initial_state_capability``.
        """
        self.logger.debug("Dependencies ready, wiring StateProxy synchronization coordinator")
        await self.start_event_intake()
        await self._install_poll_job()
        mark_ready(self, reason="StateProxy initialized")
        self._bootstrap_task = self.task_bucket.spawn(self._bootstrap_initial_sync(), name="state_proxy:bootstrap")
        # Held until on_shutdown drains it, which would absorb a failure (the initial sync's, re-raised).
        report_when_done(self._bootstrap_task, self)

    async def start_event_intake(self) -> None:
        """Start applying state-changed events to the cache and register websocket connect/disconnect observers.

        StateProxy holds no bus subscription: ``BusService.dispatch`` passes each state-changed event to
        ``apply_state_change`` before any listener for it runs, and that call writes only once this has
        set ``accepting_state_changes``. Idempotent: a no-op if already accepting.
        """
        if self.accepting_state_changes:
            return
        self.accepting_state_changes = True
        self.hassette.websocket_service.connected_observers.add(self._on_websocket_connected)
        self.hassette.websocket_service.disconnected_observers.add(self._on_websocket_disconnected)

    async def _install_poll_job(self) -> None:
        self.poll_job = await self.scheduler.run_every(
            self.load_cache,
            seconds=self.hassette.config.state_proxy_poll_interval_seconds,
            name="state_proxy_poll",
            if_exists="skip",
            mode="single",
        )

    async def _bootstrap_initial_sync(self) -> None:
        # StateProxy.depends_on excludes WebsocketService, and WebsocketService has no depends_on of
        # its own, so WebsocketService routinely reaches CONNECTED before StateProxy's own dependencies
        # (gated behind DatabaseService/SyncExecutorService) let it register its connected-observer. This
        # explicit post-registration check is what catches that race and starts sync anyway — it is not
        # redundant with the observer callbacks. Any later connection reaches the observer.
        generation = self.hassette.websocket_service.get_connected_generation()
        if generation is not None:
            await self._request_connected_synchronization(generation)

    async def on_shutdown(self) -> None:
        """Cancel all in-flight synchronization and retry work and reset the cache to empty.

        Cancels the bootstrap task, any pending retry task, and any active synchronization task;
        resets synchronization bookkeeping (freshness, maintained generation, the initial-state
        capability latch); clears the state cache; and marks the resource not-ready.
        """
        self.hassette.websocket_service.connected_observers.remove(self._on_websocket_connected)
        self.hassette.websocket_service.disconnected_observers.remove(self._on_websocket_disconnected)

        await cancel_and_drain(self._bootstrap_task)
        self._bootstrap_task = None

        await cancel_retry_task(self)

        await cancel_and_drain(self._sync_task)
        self._sync_task = None

        self._active_sync = None
        self._pending_reconnect_generation = None
        self._synchronization_status = StateSynchronizationStatus.IDLE
        self._sync_generation = None
        self._cache_freshness = StateCacheFreshness.UNAVAILABLE
        self._maintained_generation = None
        self._initial_state_capability_event.clear()
        self.poll_job = None
        self.accepting_state_changes = False
        mark_not_ready(self, reason="Shutting down")

        async with self.lock:
            self.states = {}

    def get_state(self, entity_id: str) -> "HassStateDict | None":
        """Get the current cached state for an entity.

        Args:
            entity_id: The entity ID to look up (e.g., "light.kitchen").

        Returns:
            The raw state dict if found, None otherwise. The dict is the cache's own object, not a
            copy, and other readers share it: don't mutate it.

        Raises:
            ResourceNotReadyError: If the cache freshness is UNAVAILABLE (no synchronization has
                ever committed). Once the cache has been synchronized at least once, a later
                disconnect marks it STALE rather than UNAVAILABLE, so stale reads succeed
                instead of raising.
        """
        self._check_ready()
        return self.states.get(entity_id)

    def get_fresh_state(self, entity_id: str) -> "HassStateDict | None":
        """Get the cached state for an entity only while the cache is FRESH.

        For callers that must not act on data the framework knows may be out of date, such as
        ``set_state``'s attribute merge. Never raises for an unavailable cache.

        Returns:
            The cache's own dict (don't mutate it, see ``get_state``), or None when the cache isn't
            FRESH or doesn't hold the entity.
        """
        if self._cache_freshness != StateCacheFreshness.FRESH:
            return None
        return self.states.get(entity_id)

    def _check_ready(self) -> None:
        if self._cache_freshness == StateCacheFreshness.UNAVAILABLE:
            raise ResourceNotReadyError(
                f"StateProxy cache is not available yet (freshness={self._cache_freshness}, "
                f"initial_capability={self.has_initial_state_capability()})."
            )

    def get_domain_states(self, domain: str) -> dict[str, "HassStateDict"]:
        """Get all cached states for a specific domain.

        Args:
            domain: The domain to filter by (e.g., "light").

        Returns:
            A dictionary of entity_id to state for the specified domain. The dictionary is new, but
            its state dicts are the cache's own objects (see ``get_state``): don't mutate them.

        Raises:
            ResourceNotReadyError: If the cache freshness is UNAVAILABLE (see ``get_state``).
        """
        return dict(self.yield_domain_states(domain))

    def yield_domain_states(self, domain: str) -> Generator[tuple[str, "HassStateDict"], Any, None]:
        """Yield all cached states for a specific domain.

        This method is deliberately NOT a generator function itself: the readiness check runs
        eagerly at call time, and iteration is delegated to a nested generator. Collapsing it
        into a single generator function would defer the check to the first ``next()``, so a
        caller that builds the generator without iterating it would silently read an unavailable
        cache instead of raising.

        Args:
            domain: The domain to filter by (e.g., "light").

        Yields:
            Tuples of (entity_id, state) for the specified domain.

        Raises:
            ResourceNotReadyError: If the cache freshness is UNAVAILABLE (see ``get_state``).
        """
        self._check_ready()

        def iter_states() -> Generator[tuple[str, "HassStateDict"], Any, None]:
            for eid, state in list(self.states.items()):
                try:
                    if extract_domain(eid) == domain:
                        yield eid, state
                except ValueError:
                    self.logger.warning("State for entity %s has invalid 'entity_id' value", eid)

        return iter_states()

    async def apply_state_change(self, event: RawStateChangeEvent) -> None:
        """Apply a state_changed event to the cache.

        ``BusService.dispatch`` awaits this before spawning any listener for the event, so a handler
        reading the cache sees at least this event's state. A no-op until ``start_event_intake`` and
        after shutdown.

        Rejects events whose websocket generation does not match the current (or, while
        disconnected, last-maintained) generation, so a stale event from a superseded connection
        cannot corrupt the cache. Every other event applies: ``last_updated`` is not compared,
        since one connection delivers events in order. One accepted transient: an event still
        queued on the bus when a synchronization commits applies after it and can briefly step the
        entity back, until the next queued event for it lands. An echo that lands after a newer
        ``set_state`` reply was stored (``store_write_reply``) can step the entity back the same way. Accepted removals
        and updates are also appended to the in-flight synchronization journal, if one is active, so
        a concurrent full synchronization can replay them over its fetch (see ``_build_candidate_states``
        for why the fetch plus the journal is complete).

        The stored dict is the event's own ``new_state``, never copied or edited afterwards.
        ``DomainStates`` relies on that: it reuses a converted model while the stored dict is the
        same object.
        """
        if not self.accepting_state_changes:
            return
        entity_id = event.payload.data.entity_id
        old_state_dict = event.payload.data.old_state
        new_state_dict = event.payload.data.new_state
        event_generation = event.websocket_generation
        current_generation = self.hassette.websocket_service.get_connected_generation()
        if event_generation is None:
            event_generation = current_generation
        else:
            # While disconnected, current_generation is None — fall back to the last generation
            # this cache actually committed, so an event carrying a stale generation from a prior
            # connection is still rejected instead of falling through unconditionally accepted.
            reference_generation = current_generation if current_generation is not None else self._maintained_generation
            if reference_generation is not None and event_generation != reference_generation:
                self.logger.debug(
                    "Ignoring stale state event for %s from generation %s (reference=%s)",
                    entity_id,
                    event_generation,
                    reference_generation,
                )
                return

        self.logger.debug("State changed event for %s", entity_id)
        async with self.lock:
            if new_state_dict is None:
                if entity_id in self.states:
                    self.states.pop(entity_id)
                    self._append_journal_operation(entity_id, None, event_generation)
                    self.logger.debug("Removed state for %s", entity_id)
                    return
                self.logger.debug("Ignoring removal of unknown entity %s", entity_id)
                self._append_journal_operation(entity_id, None, event_generation)
                return

            self.states[entity_id] = new_state_dict
            self._append_journal_operation(entity_id, new_state_dict, event_generation)
            if old_state_dict is None:
                self.logger.debug("Added state for %s", entity_id)
            else:
                self.logger.debug("Updated state for %s", entity_id)

    async def store_write_reply(self, entity_id: str, state: Any) -> WriteReplyOutcome:
        """Store Home Assistant's reply to a successful ``set_state`` POST as the entity's cached state.

        One of the cache's per-entity write paths, beside ``apply_state_change`` and
        ``evict_deleted_entity`` (synchronization commits and shutdown replace the whole map). It exists so a
        ``set_state`` made right after another one on the same entity merges against the first one's attributes
        before that write's ``state_changed`` event arrives.

        It is a freshness hint, not an event: it isn't journaled and carries no generation, and no listener
        fires from it. The entity's own event still applies when it arrives, even after a newer reply was stored
        (``apply_state_change`` compares no stamps), and a synchronization that commits over the stored reply is
        corrected by that event. It stores only while the cache is FRESH, and only over an absent entry or one
        whose ``last_updated`` is older than the reply's. The stored dict is a deep copy, so the cache owns an
        object no caller holds.

        Args:
            entity_id: The entity the write targeted, and the key the reply is stored under. The caller passes
                it so a malformed reply can't pick the key, and so the warning can name the entity.
            state: The reply, the entity's full new state. A reply that isn't a dict, or has no parsable
                ``last_updated``, is not stored: Home Assistant always sends both, so either means its reply
                contract changed and the write-back has stopped working, which is logged as a WARNING.

        Returns:
            Whether the reply was stored, or which condition skipped it.
        """
        if not isinstance(state, dict):
            return self.reject_malformed_reply(entity_id, f"is a {type(state).__name__}, not a state dict")
        reply = cast("HassStateDict", state)
        reply_updated = parse_last_updated(reply)
        if reply_updated is None:
            return self.reject_malformed_reply(entity_id, "has no parsable last_updated")
        async with self.lock:
            if self._cache_freshness != StateCacheFreshness.FRESH:
                return WriteReplyOutcome.NOT_FRESH
            cached = self.states.get(entity_id)
            cached_updated = parse_last_updated(cached) if cached is not None else None
            if cached_updated is not None and cached_updated >= reply_updated:
                return WriteReplyOutcome.NOT_NEWER
            self.states[entity_id] = copy.deepcopy(reply)
            return WriteReplyOutcome.STORED

    def reject_malformed_reply(self, entity_id: str, problem: str) -> WriteReplyOutcome:
        self.logger.warning(
            "set_state reply for %s %s; the state cache was not updated",
            entity_id,
            problem,
            extra={"entity_id": entity_id},
        )
        return WriteReplyOutcome.MALFORMED

    async def evict_deleted_entity(self, entity_id: str) -> bool:
        """Drop an entity this process just deleted from Home Assistant, ahead of its removal event.

        Without it, a ``set_state`` made right after ``delete_entity`` would find the deleted entity in the
        cache and merge its attributes into the recreated one. Like ``store_write_reply`` it is a hint, not an
        event: it isn't journaled, it acts only while the cache is FRESH, and the removal event still applies
        (a no-op once the entry is gone). A ``set_state`` still in flight on the same entity can store it again
        afterwards; that is the racing-delete limitation the ``set_state`` docs describe.

        Returns:
            True if an entry was dropped.
        """
        async with self.lock:
            if self._cache_freshness != StateCacheFreshness.FRESH:
                return False
            return self.states.pop(entity_id, None) is not None

    def _append_journal_operation(
        self,
        entity_id: str,
        state: "HassStateDict | None",
        event_generation: int | None,
    ) -> None:
        active_sync = self._active_sync
        if active_sync is None:
            return
        if event_generation is None or active_sync.generation != event_generation:
            return
        active_sync.journal.append(JournalOperation(entity_id=entity_id, state=state))

    async def on_disconnect(self) -> None:
        """Handle websocket disconnection.

        Cancels any pending retry task and detaches the active synchronization task (cancelling
        it if still running), then downgrades the cache freshness: to STALE if the initial-state
        capability has already been reached (so already-running apps keep reading stale data),
        or to UNAVAILABLE otherwise.
        """
        await cancel_retry_task(self)

        sync_task = await self._detach_active_sync_task()
        if sync_task is not None:
            sync_task.cancel()
            await asyncio.gather(sync_task, return_exceptions=True)

        self.downgrade_cache_freshness()

    def downgrade_cache_freshness(self) -> None:
        """Mark the cache STALE if the initial-state capability was reached, else UNAVAILABLE."""
        if self.has_initial_state_capability():
            self._cache_freshness = StateCacheFreshness.STALE
        else:
            self._cache_freshness = StateCacheFreshness.UNAVAILABLE

    async def on_reconnect(self) -> None:
        """Handle websocket reconnection by requesting a synchronization for the new generation.

        A no-op if the websocket has no current connected generation (e.g. a subsequent
        disconnect already invalidated it by the time this handler runs).
        """
        generation = self.hassette.websocket_service.get_connected_generation()
        if generation is None:
            return
        await self._request_connected_synchronization(generation)

    async def _on_websocket_connected(self, generation: int) -> None:
        await self._request_connected_synchronization(generation)

    async def _on_websocket_disconnected(self) -> None:
        await self.on_disconnect()

    async def load_cache(self) -> None:
        """Refresh the state cache via a poll-triggered synchronization.

        Called periodically by the poll job to keep the cache fresh between reconnects.
        A no-op if there is no current connected generation.
        """
        generation = self.hassette.websocket_service.get_connected_generation()
        if generation is None:
            self.logger.debug("Skipping poll refresh without an active connected generation")
            return
        await self._request_poll_synchronization(generation)

    async def _request_poll_synchronization(self, generation: int) -> None:
        """Handle a periodic poll tick: upgrade to a full connected sync if one is owed.

        Skips entirely if a synchronization is already active. Otherwise starts a RECONNECT/
        INITIAL sync if the cache isn't fresh for this generation (``_needs_connected_synchronization``),
        or a plain POLL sync otherwise.
        """
        async with self._sync_control_lock:
            cancel_retry_task_locked_if_superseded(self, generation)
            active_task = self._active_sync_task()
            if active_task is not None:
                self.logger.debug("Skipping poll refresh during active synchronization")
                return
            if self._needs_connected_synchronization(generation):
                task = self._start_sync_task(
                    generation,
                    self._determine_connected_sync_status(),
                )
            else:
                task = self._start_sync_task(generation, StateSynchronizationStatus.POLL)
        await wait_for_sync_task(task)

    async def _request_connected_synchronization(self, generation: int) -> None:
        """Ensure a synchronization for ``generation`` runs, deferring to or superseding one in flight.

        If a synchronization is already active for a different generation (or is a mere POLL),
        this records ``generation`` as pending and loops back around once that task finishes,
        rather than starting a second concurrent synchronization. If no synchronization is
        needed for the (possibly superseded-and-updated) generation, this returns without
        starting one.
        """
        while True:
            started_new_task = False
            continue_after_active_task = False
            async with self._sync_control_lock:
                cancel_retry_task_locked_if_superseded(self, generation)
                active_task = self._active_sync_task()
                if active_task is not None:
                    if self._synchronization_status == StateSynchronizationStatus.POLL or (
                        self._sync_generation is not None and self._sync_generation != generation
                    ):
                        self._pending_reconnect_generation = generation
                        continue_after_active_task = True
                    task = active_task
                else:
                    pending_generation = self._pending_reconnect_generation
                    if pending_generation is not None:
                        generation = pending_generation
                    if not self._needs_connected_synchronization(generation):
                        if self._pending_reconnect_generation == generation:
                            self._pending_reconnect_generation = None
                        return
                    status = self._determine_connected_sync_status()
                    self._pending_reconnect_generation = None
                    task = self._start_sync_task(generation, status)
                    started_new_task = True
            if not await wait_for_sync_task(task):
                # Cancelled by on_disconnect or on_shutdown: this generation is gone, and the next connected
                # signal issues its own request.
                return
            if started_new_task or not continue_after_active_task:
                return

    def _active_sync_task(self) -> asyncio.Task[None] | None:
        if self._sync_task is None or self._sync_task.done():
            return None
        return self._sync_task

    def _needs_connected_synchronization(self, generation: int) -> bool:
        """Return whether the cache is out of date for ``generation`` and needs a full sync.

        True if the initial-state capability hasn't opened yet, if the cache was last
        synchronized against a different generation, or if the cache freshness has dropped
        below FRESH (e.g. a prior synchronization failed).
        """
        if not self.has_initial_state_capability():
            return True
        if self._maintained_generation != generation:
            return True
        return self._cache_freshness != StateCacheFreshness.FRESH

    def _determine_connected_sync_status(self) -> StateSynchronizationStatus:
        """Classify which kind of full synchronization a connected-generation request should run.

        Only called once ``_needs_connected_synchronization`` has returned True, so the cache is
        known to be out of date: INITIAL if the initial-state capability hasn't opened yet
        (first-ever sync), otherwise RECONNECT.
        """
        if not self.has_initial_state_capability():
            return StateSynchronizationStatus.INITIAL
        return StateSynchronizationStatus.RECONNECT

    def _start_sync_task(self, generation: int, status: StateSynchronizationStatus) -> asyncio.Task[None]:
        self._synchronization_status = status
        self._sync_generation = generation
        request_id = next(self._request_ids)
        task = self.task_bucket.spawn(
            self._run_synchronization(request_id=request_id, generation=generation, status=status),
            name=f"state_proxy:sync:{status}:{generation}:{request_id}",
        )
        self._sync_task = task
        return task

    async def _run_synchronization(
        self,
        *,
        request_id: int,
        generation: int,
        status: StateSynchronizationStatus,
    ) -> None:
        """Run one full synchronization pass: fetch and commit, or handle failure.

        Fetches every entity's current state, replays the state-changed events journaled since
        the synchronization began on top of it (see ``_build_candidate_states`` and
        ``_commit_candidate_states``), and commits the result. On failure, logs (a full
        traceback for the first failure per generation, a downgraded one-line warning for
        repeats) and defers to ``handle_synchronization_failure`` for freshness/retry handling.
        Always detaches itself as the active synchronization in the ``finally`` block, regardless
        of outcome.
        """
        current_task = asyncio.current_task()
        if current_task is None:
            raise RuntimeError("StateProxy synchronization must run inside an asyncio task")
        await self._begin_synchronization(request_id=request_id, generation=generation, status=status)
        try:
            raw_states = await self.hassette.api.get_states_raw()
            candidate_states = self._build_candidate_states(raw_states)
            await self._commit_candidate_states(
                request_id=request_id,
                generation=generation,
                status=status,
                candidate_states=candidate_states,
            )
        except Exception as exc:
            if self._last_logged_sync_failure_generation == generation:
                self.logger.warning(
                    "State synchronization still failing (%s generation=%s): %s", status, generation, exc
                )
            else:
                self.logger.exception("State synchronization failed (%s generation=%s)", status, generation)
                self._last_logged_sync_failure_generation = generation
            await handle_synchronization_failure(self, generation)
        finally:
            await self._finish_synchronization(request_id=request_id, task=current_task)

    async def _begin_synchronization(
        self,
        *,
        request_id: int,
        generation: int,
        status: StateSynchronizationStatus,
    ) -> None:
        async with self.lock:
            self._active_sync = ActiveSynchronization(
                request_id=request_id,
                generation=generation,
                status=status,
                journal=[],
            )

    def _build_candidate_states(self, raw_states: list["HassStateDict"]) -> dict[str, "HassStateDict"]:
        """Index a fresh bulk fetch by entity id; the fetched state is the candidate for every entity.

        Home Assistant writes its state machine before firing ``state_changed``, so the fetch holds
        every Home Assistant change the cache held when the synchronization began. An entry written
        straight into the cache (as the test harness's ``seed_state`` does) is replaced by the fetch.
        Events observed after that are in the journal, which ``_commit_candidate_states`` replays on
        top of this result.
        """
        candidate_states: dict[str, HassStateDict] = {}
        for state in raw_states:
            entity_id = state.get("entity_id")
            if not entity_id:
                continue
            candidate_states[entity_id] = state
        return candidate_states

    async def _commit_candidate_states(
        self,
        *,
        request_id: int,
        generation: int,
        status: StateSynchronizationStatus,
        candidate_states: dict[str, "HassStateDict"],
    ) -> bool:
        """Commit a synchronization's fetched states, journal replayed on top, as the new cache if still valid.

        Abandons the commit (returns False, leaves the cache untouched) if this synchronization
        is no longer the active one for its request_id/generation, or if ``generation`` is no
        longer the currently connected generation — both indicate a newer synchronization or
        reconnect has superseded this one. Otherwise, replays the journal captured during the
        fetch on top of ``candidate_states`` (journal entries win, since they are the newest
        known state), installs the result as ``self.states``, marks the cache FRESH, resets the
        retry/failure-logging counters, and — for an INITIAL synchronization — opens the
        initial-state capability latch.
        """
        async with self.lock:
            active_sync = self._active_sync
            if active_sync is None or active_sync.request_id != request_id or active_sync.generation != generation:
                self.logger.debug(
                    "Abandoning synchronization commit: active_sync mismatch (request_id=%s, generation=%s, "
                    "active_sync=%s)",
                    request_id,
                    generation,
                    active_sync,
                )
                return False

            if self.hassette.websocket_service.get_connected_generation() != generation:
                self.logger.debug(
                    "Abandoning synchronization commit: generation %s is no longer the connected generation (%s)",
                    generation,
                    self.hassette.websocket_service.get_connected_generation(),
                )
                return False

            for operation in active_sync.journal:
                if operation.state is None:
                    candidate_states.pop(operation.entity_id, None)
                else:
                    candidate_states[operation.entity_id] = operation.state

            self.states = candidate_states
            self._cache_freshness = StateCacheFreshness.FRESH
            self._maintained_generation = generation
            self._retry_attempt = 0
            self._last_logged_sync_failure_generation = None
            if status == StateSynchronizationStatus.INITIAL:
                self._initial_state_capability_event.set()
            return True

    async def _detach_active_sync_task(self) -> asyncio.Task[None] | None:
        async with self._sync_control_lock:
            task = self._sync_task
            self._sync_task = None
            self._sync_generation = None
            self._pending_reconnect_generation = None
            self._synchronization_status = StateSynchronizationStatus.IDLE
        async with self.lock:
            self._active_sync = None
        return task

    async def _finish_synchronization(
        self,
        *,
        request_id: int,
        task: asyncio.Task[None],
    ) -> None:
        async with self.lock:
            if self._active_sync is not None and self._active_sync.request_id == request_id:
                self._active_sync = None

        async with self._sync_control_lock:
            if self._sync_task is task:
                self._sync_task = None
                self._sync_generation = None
                self._synchronization_status = StateSynchronizationStatus.IDLE


async def wait_for_sync_task(task: asyncio.Task[None]) -> bool:
    """Wait for a shared synchronization task without coupling to its cancellation.

    The sync task is shared by every requester (poll job, connected observers, retries), and
    ``on_disconnect`` cancels it. Awaiting it directly would re-raise that ``CancelledError`` in
    each requester, making a disconnect look like the requester itself was cancelled. Cancelling
    the requester likewise leaves the shared task running.

    Returns:
        False if the task was cancelled, True if it completed. Any other exception the task
        raised is re-raised.
    """
    await asyncio.wait([task])
    if task.cancelled():
        return False
    task.result()
    return True


def parse_last_updated(state: "HassStateDict") -> Instant | None:
    """The state's ``last_updated`` as an ``Instant``, or None when it is missing or not an ISO timestamp."""
    raw = state.get("last_updated")
    if not isinstance(raw, str):
        return None
    try:
        return Instant.parse_iso(raw)
    except ValueError:
        return None
