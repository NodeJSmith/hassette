"""Listener tracking and removal methods of :class:`~hassette.bus.bus.Bus`."""

import threading
import typing

from hassette.exceptions import DuplicateListenerError, ListenerNameRequiredError
from hassette.types.types import IfExistsPolicy

from .listeners import Listener, Subscription

if typing.TYPE_CHECKING:
    import asyncio
    import logging

    from hassette import Hassette
    from hassette.events.base import AnyEvent
    from hassette.task_bucket import TaskBucket

    from .wait_for_cancellations import WaitForCancellationLog


class BusListenerRegistryMixin:
    """Adding, removing and listing the listeners one :class:`~hassette.bus.bus.Bus` owns."""

    # Provided by Resource / Bus; declared here for type narrowing within the mixin. Bus.wait_for fills
    # _wait_for_futures, and Bus.on_shutdown sets the two shutdown fields that _on_listener_removed reads.
    hassette: "Hassette"
    logger: "logging.Logger"
    task_bucket: "TaskBucket"
    _registered_listeners: dict[tuple[str, str | None, str, str], Listener]
    _wait_for_futures: "dict[int, asyncio.Future[AnyEvent]]"
    _shutting_down: bool
    _shutdown_cancelled_wait_for_count: int
    _wait_for_cancel_log: "WaitForCancellationLog"

    if typing.TYPE_CHECKING:

        @property
        def owner_id(self) -> str:
            """Type-checking stub for :attr:`Resource.owner_id`, the owning resource's unique name."""
            ...

    def _on_listener_removed(self, listener: "Listener") -> None:
        """Removal callback each listener this bus registers carries; BusService calls it on every removal path.

        That includes this bus's own shutdown and calls after it, so it must stay safe then: the shutdown and walk-away
        paths clear _registered_listeners first, so the natural-key check below fails and no removed_at is written.

        Closes the once-fire gap: the dispatch finally block calls BusService.remove_listener
        directly without going through Bus.remove_listener, leaving the natural key stale and
        removed_at unwritten. This callback pops the key and queues mark_listener_cancelled.

        The write guard (key must still map to this listener) prevents a double write when Bus.remove_listener
        already popped the key and queued it, and keeps a replacement's key when a replaced listener is removed late.

        Accepted trade-off: during shutdown, remove_all_listeners clears _registered_listeners before
        remove_listeners_by_owner runs, so a once-listener firing concurrently with teardown finds its key gone and
        skips its removed_at write. Only a telemetry write in a narrow teardown window is lost (no routing impact).
        """
        # wait_for cleanup: fires on every removal path; `not fut.done()` skips futures a once-fire already resolved.
        # Sync-facade removals run this on a worker thread: the dict pops are GIL-atomic, but Future.cancel() isn't
        # thread-safe, so the cancel goes through the future's own loop (also when loop_thread_id is still None).
        fut = self._wait_for_futures.pop(listener.listener_id, None)
        if fut is not None and not fut.done():
            if self._shutting_down:
                self._shutdown_cancelled_wait_for_count += 1
            else:
                self._wait_for_cancel_log.record(listener, len(self._wait_for_futures))
            if threading.get_ident() == self.hassette.loop_thread_id:
                fut.cancel()
            else:
                fut.get_loop().call_soon_threadsafe(fut.cancel)

        if listener.identity.name is None:
            # Cancel-listeners (create_cancel_listener) are never tracked in _registered_listeners,
            # so there is nothing to pop. Returning early also avoids building a natural key whose
            # name falls back to "" (_listener_natural_key), which could alias a real listener.
            return
        natural_key = self._listener_natural_key(listener)
        if self._registered_listeners.get(natural_key) is listener:
            self._registered_listeners.pop(natural_key, None)
            self._mark_cancelled(listener)

    def add_listener(
        self,
        listener: "Listener",
        *,
        if_exists: IfExistsPolicy = "error",
    ) -> Subscription:
        """Add a pre-built listener to the bus.

        This is the direct entry point for callers that construct a ``Listener`` externally. The normal registration
        flow (``on_state_change``, ``on()``, etc.) goes through ``_on_internal`` instead.

        Args:
            listener: The pre-built listener to add.
            if_exists: Behavior when a listener with the same natural key already exists.
                ``"error"`` (default) raises ``DuplicateListenerError``.
                ``"skip"`` returns a subscription to the existing listener when configs match.
                ``"replace"`` cancels the existing listener and registers the new one.

        Returns:
            A subscription to the added listener (or the existing listener on skip).

        Raises:
            ListenerNameRequiredError: If the listener has no ``name`` (required for all DB-registered
                listeners, including once-listeners; cancel-listeners bypass this path entirely).
            DuplicateListenerError: If the listener's natural key is already registered and
                ``if_exists="error"``.
        """
        # Synchronous validation runs before the handle is constructed (design Edge Cases).
        if not listener.identity.name:
            raise ListenerNameRequiredError(handler_method=listener.identity.handler_name, topic=listener.topic)
        return self._resolve_and_register(listener, if_exists=if_exists)

    def _resolve_collision(
        self,
        listener: "Listener",
        *,
        if_exists: IfExistsPolicy = "error",
    ) -> "Listener | None":
        """Resolve a potential registration collision using the if_exists policy.

        Mutates the per-bus key registry as a side effect — this is the single point where
        in-session duplicate detection and resolution happens.

        On skip short-circuit (matching existing listener), returns the existing ``Listener`` so the caller can wrap it
        in a ``Subscription``. Returns ``None`` on the proceed path (no existing, or replace after unrouting the old),
        meaning the caller should register the new listener normally (on replace its upsert reuses the old row).

        Collision semantics:
        - No existing listener → register the key, return ``None`` (proceed).
        - Existing + ``if_exists="error"`` → raise ``DuplicateListenerError``.
        - Existing + ``if_exists="replace"`` → unroute the existing listener, register the new key, return ``None``.
        - Existing + ``if_exists="skip"`` and configs match → return the existing listener
          (short-circuit; the caller does NOT register the new one).
        - Existing + ``if_exists="skip"`` and configs differ → raise ``ValueError`` listing
          the changed fields (from ``diff_fields``).

        All listeners — including once-listeners — participate in collision tracking.
        """
        natural_key = self._listener_natural_key(listener)
        existing = self._registered_listeners.get(natural_key)
        if existing is not None:
            if if_exists == "replace":
                self.logger.debug(
                    "Replacing existing listener '%s' on topic '%s'", listener.identity.name, listener.topic
                )
                # Pop first so _on_listener_removed writes no removed_at: the replacement's upsert reuses the row.
                self._registered_listeners.pop(natural_key)
                self.hassette.bus_service.remove_listener(existing)
            elif if_exists == "skip" and existing.config_matches(listener):
                return existing
            elif if_exists == "skip":
                changed_fields = existing.diff_fields(listener)
                msg = (
                    f"A listener named '{listener.identity.name}' on topic '{listener.topic}' already exists "
                    f"but its configuration has changed (changed fields: {', '.join(changed_fields)})"
                )
                if "predicate" in changed_fields:
                    msg += (
                        ". Note: lambda/closure predicates compare by identity — two fresh lambdas with "
                        "identical bodies are not equal; use a named predicate function or if_exists='replace'"
                    )
                raise ValueError(msg)
            else:
                raise DuplicateListenerError(
                    name=listener.identity.name or "",
                    topic=listener.topic,
                    existing_handler=existing.identity.handler_name,
                    duplicate_handler=listener.identity.handler_name,
                )
        self._registered_listeners[natural_key] = listener
        return None

    def _resolve_and_register(
        self,
        listener: "Listener",
        *,
        if_exists: IfExistsPolicy,
    ) -> Subscription:
        """Resolve a collision then register the listener, returning its Subscription.

        The body for both add_listener and _on_internal. Everything that can raise runs before any state changes:
        the registration record is built (user-extensible predicate descriptions included) before the collision is
        resolved, so a raise leaves nothing reserved and the name can be registered again.

        On the skip short-circuit, returns a subscription wrapping the existing listener. On the replace path the
        old listener is unrouted and the replacement's upsert claims the same row, so no ``removed_at`` is written
        for the old one.
        """
        self.task_bucket.require_loop_thread("Bus registration", "self.bus.sync")
        registration = self.hassette.bus_service.build_registration(listener)
        existing = self._resolve_collision(listener, if_exists=if_exists)
        if existing is not None:
            # skip short-circuit: return a subscription wrapping the existing listener.
            return Subscription(existing, lambda: self.remove_listener(existing))

        # Attached before the service sees the listener, so every removal path from here on reaches this bus.
        listener._on_removed = self._on_listener_removed
        self.hassette.bus_service.add_listener(listener, registration)
        return Subscription(listener, lambda: self.remove_listener(listener))

    def _listener_natural_key(self, listener: "Listener") -> tuple[str, str | None, str, str]:
        """Compute the natural key tuple for a listener (for collision tracking).

        CANONICAL form: ``(app_key, instance_name, name, topic)``.
        Matches the SQL unique index defined in 018.sql and the repository upsert ON CONFLICT target.
        A framework listener's instance name is None here; only its stored row holds the reserved value
        (``stored_instance_name``).
        """
        identity = listener.identity
        return (identity.app_key, identity.instance_name, identity.name or "", listener.topic)

    def remove_listener(self, listener: "Listener") -> None:
        """Remove a listener from the bus and persist cancellation to the database.

        Pops the natural key while it still maps to this listener, removes the listener from routing (via BusService),
        and queues ``mark_listener_cancelled``, mirroring ``Scheduler.remove_job``. A superseded listener (its key now
        maps to an if_exists="replace" replacement) skips that write: the upsert gave the replacement the same DB row.

        BusService.remove_listener also fires _on_listener_removed, which only queues the write while the key still
        maps to the listener, so popping the key first here avoids a double write.

        Safe from any thread: called off the loop (a sync handler cancelling its subscription), it runs on the loop
        thread and waits there, since releasing the guard cancels tasks and resolves futures.

        A listener that is already cancelled and unrouted is a no-op: the removal that unrouted it already queued
        its removed_at write, and a repeat would queue a second one. One that is cancelled but still routed (its
        ``Listener.cancel()`` was called directly) is removed as usual.
        """
        if not self.task_bucket.in_loop_thread():
            self.task_bucket.run_callback_sync(lambda: self.remove_listener(listener), capture_source=False)
            return
        if listener.is_cancelled and not self.hassette.bus_service.router.is_routed(listener):
            # An earlier removal already wrote removed_at (or the once-fire path did); a repeat is a no-op.
            return
        natural_key = self._listener_natural_key(listener)
        current = self._registered_listeners.get(natural_key)
        if current is listener:
            self._registered_listeners.pop(natural_key, None)
        self.hassette.bus_service.remove_listener(listener)
        # Write removed_at when the key mapped to this listener, or was already gone (a once-fire or an earlier
        # removal popped it). Skip it when the key now maps to a replacement, which owns the same row.
        if current is None or current is listener:
            self._mark_cancelled(listener)

    def _mark_cancelled(self, listener: "Listener") -> None:
        """Queue the listener row's ``removed_at`` write at the call, in issue order, if ``db_id`` is set."""
        if listener.db_id is not None:
            self.hassette.bus_service.mark_listener_cancelled(listener.db_id)

    def remove_all_listeners(self) -> None:
        """Remove all listeners owned by this bus's owner. Safe from any thread, as ``remove_listener``."""
        if not self.task_bucket.in_loop_thread():
            self.task_bucket.run_callback_sync(self.remove_all_listeners, capture_source=False)
            return
        # Pre-clear is load-bearing: it must run before remove_listeners_by_owner so _on_listener_removed's identity
        # check (_registered_listeners.get(natural_key) is listener) fails and no removed_at write is queued on clean
        # shutdown (shutdown maps to retired_at via reconciliation, not removed_at).
        self._registered_listeners.clear()
        self.hassette.bus_service.remove_listeners_by_owner(self.owner_id)

    def get_listeners(self) -> list["Listener"]:
        """Get all listeners owned by this bus's owner."""
        return self.hassette.bus_service.get_listeners_by_owner(self.owner_id)
