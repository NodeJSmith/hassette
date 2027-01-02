"""Event bus for subscribing to Home Assistant and Hassette events with powerful filtering.

The Bus provides a clean interface for listening to state changes, service calls, and other events
from Home Assistant. Each app gets its own Bus instance that automatically manages subscriptions
and cleanup. Use predicates and conditions to filter events precisely.

Registration methods (``on_state_change``, ``on_attribute_change``, ``on_call_service``,
``on``, etc.) are plain calls that return a ``Subscription``. The ``name=`` parameter is required on
every call — omitting it raises ``TypeError``; an empty string raises ``ListenerNameRequiredError``.
The listener is routable, and ``sub.listener.db_id`` set, when the call returns; its telemetry row
is written in the background.

Examples:
    Basic state change subscription

    ```python
    # Listen to all changes on an entity — name= is required
    self.bus.on_state_change("light.kitchen", handler=self.on_light_change, name="kitchen_light")
    ```

    State change with value filters

    ```python
    # Only when light turns on
    self.bus.on_state_change("light.kitchen", changed_to="on", handler=self.on_light_on, name="kitchen_on")

    # Only when temperature increases above 20
    self.bus.on_state_change(
        "sensor.temperature",
        changed_to=lambda temp: temp > 20,
        handler=self.on_temp_high,
        name="temp_high",
    )
    ```

    Attribute change monitoring

    ```python
    # Monitor battery level changes
    self.bus.on_attribute_change(
        "sensor.phone_battery",
        "battery_level",
        handler=self.on_battery_change,
        name="phone_battery",
    )
    ```

    Service call interception

    ```python
    # Listen to light service calls
    self.bus.on_call_service(
        domain="light",
        service="turn_on",
        handler=self.on_light_service_call,
        name="light_turn_on",
    )
    ```

    Using glob patterns and complex predicates

    ```python
    from hassette import C

    # All lights in kitchen
    self.bus.on_state_change("light.*kitchen*", handler=self.on_kitchen_light, name="kitchen_lights")

    # Comparison condition - temperature increased
    self.bus.on_state_change(
        "sensor.temperature",
        changed=C.Increased(),
        handler=self.on_high_temp,
        name="temp_increased",
    )
    ```

    Event options for timing control

    ```python
    # Run only once
    self.bus.on_state_change("light.kitchen", handler=handler, once=True, name="kitchen_once")

    # Debounce rapid changes (wait 5 seconds after last event)
    self.bus.on_state_change("sensor.motion", handler=handler, debounce=5.0, name="motion_debounced")

    # Throttle frequent events (max once per 10 seconds)
    self.bus.on_state_change("sensor.temperature", handler=handler, throttle=10.0, name="temp_throttled")
    ```
"""

import asyncio
import logging
import typing
from collections.abc import Mapping
from typing import Any, Unpack

from hassette_wire import BackpressurePolicy, ExecutionMode, LogLevel

from hassette.const import FalseySentinel
from hassette.dispatch_slots import without_dispatch_slot
from hassette.event_handling import predicates as P
from hassette.events.base import AnyEvent, Event, HassettePayload
from hassette.execution_mode import resolve_execution_mode
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready
from hassette.types.types import IfExistsPolicy, WhereClause
from hassette.utils.func_utils import callable_name, callable_short_name
from hassette.utils.source_capture import capture_registration_source

from .entity_registration import warn_if_unknown_entity
from .event_shortcuts import BusEventShortcutsMixin
from .invoker import HandlerInvoker
from .listener_registry import BusListenerRegistryMixin
from .listeners import EntityWatch, Listener, ListenerIdentity, ListenerOptions, Subscription
from .options import Options
from .sync import BusSyncFacade
from .validation import require_name
from .wait_for_cancellations import WaitForCancellationLog

if typing.TYPE_CHECKING:
    from collections.abc import Sequence

    from hassette import Hassette
    from hassette.types import HandlerType, Predicate
    from hassette.types.types import BusErrorHandlerType


WAIT_FOR_PENDING_WARNING_THRESHOLD = 20
"""Pending `wait_for` future count that triggers a leak-observability WARNING (FR#11)."""

WAIT_FOR_HANDLER_METHOD = "hassette.bus.bus.Bus.wait_for.<locals>._handler"
"""The ``handler_method`` stored for every `wait_for` listener, whatever its name. Telemetry recognizes a wait by it,
including in rows already stored: if `wait_for`'s inner handler is renamed or moved, queries must match the old value
as well as the new one."""


class Bus(BusEventShortcutsMixin, BusListenerRegistryMixin, Resource):
    """Individual event bus instance for a specific owner (e.g., App or Service)."""

    # State, attribute and service-call subscriptions are in entity_subscriptions.py, named-event shortcuts in
    # event_shortcuts.py, and listener tracking and removal in listener_registry.py. Several tools list these modules
    # by name; .claude/rules/bus-internals.md says which to update when adding one.

    sync: BusSyncFacade
    """Synchronous facade for registering listeners from sync code (e.g. ``AppSync`` hooks)."""

    def __init__(self, hassette: "Hassette", *, parent: Resource | None = None) -> None:
        super().__init__(hassette, parent=parent)
        if self.parent is None:
            raise RuntimeError("Bus requires a parent Resource for telemetry identity (app_key/source_tier)")
        self._registered_listeners: dict[tuple[str, str | None, str, str], Listener] = {}
        self._error_handler: BusErrorHandlerType | None = None
        self.sync = self.add_child(BusSyncFacade, bus=self)

        # Pending `wait_for` futures keyed by the listener's in-memory listener_id (not its db_id, which a listener
        # only lacks before registration): filled in wait_for(), cancelled in _on_listener_removed().
        self._wait_for_futures: dict[int, asyncio.Future[AnyEvent]] = {}

        # Set during on_shutdown()'s remove_all_listeners() so _on_listener_removed logs one summary line instead of
        # a WARNING per pending wait_for future — concurrent waits at a clean teardown are routine, not a problem.
        self._shutting_down = False
        self._shutdown_cancelled_wait_for_count = 0
        # Outside shutdown, cancellations get a rate-limited WARNING so they can't bury the pending-count leak WARNING.
        self._wait_for_cancel_log = WaitForCancellationLog(self.logger)

    async def on_initialize(self) -> None:
        """Mark the bus ready, keeping what the owner's hooks registered: they run before this child initializes."""
        mark_ready(self, reason="Bus initialized")

    async def on_shutdown(self) -> None:
        """Cleanup the error handler and all listeners owned by this bus's owner on shutdown."""
        self._error_handler = None
        self._shutting_down = True
        self._shutdown_cancelled_wait_for_count = 0
        try:
            self.remove_all_listeners()
        finally:
            self._shutting_down = False
            if self._shutdown_cancelled_wait_for_count:
                self.logger.warning(
                    "Cancelled %d pending wait_for future(s) during shutdown",
                    self._shutdown_cancelled_wait_for_count,
                )

    def on_error(self, handler: "BusErrorHandlerType") -> None:
        """Register an app-level error handler for this bus.

        The handler is called when any listener on this bus raises an exception (including ``TimeoutError``) and
        the listener does not have its own per-registration error handler.

        This is an app-level fallback — it is resolved at dispatch time, not at listener registration time. A later call
        to ``on_error()`` replaces any previously registered handler.

        Note: error handlers are spawned as fire-and-forget tasks. Handlers spawned near app shutdown may be cancelled
        before they complete. Do not rely on error handlers for delivery-critical alerting during system teardown.

        Args:
            handler: A sync or async callable that accepts a :class:`~hassette.bus.error_context.BusErrorContext`.
        """
        self._error_handler = handler

    @property
    def config_log_level(self) -> LogLevel:
        """Return the log level from the config for this resource."""
        return self.hassette.config.logging.bus_service

    async def emit(self, topic: str, data: object) -> None:
        """Broadcast data to all subscribers of the given topic.

        Subscribers annotated with ``D.EventData[T]`` receive ``data`` pre-extracted.
        If the internal event stream is closed (during shutdown), the event is silently dropped.
        """
        payload = HassettePayload(data=data)
        event = Event(topic=topic, payload=payload)
        await self.hassette.send_event(event)

    def on(
        self,
        *,
        topic: str,
        handler: "HandlerType",
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to an event topic with optional filtering and modifiers.

        This is the public registration method for raw topic subscriptions. The listener is routable, and
        ``sub.listener.db_id`` set, when the call returns.

        Args:
            topic: The event topic to listen to.
            handler: The function to call when the event matches.
            where: Optional predicates to filter events. These can be custom callables or predefined predicates from
                `hassette.event_handling.predicates`. They will receive the full event for evaluation.
            kwargs: Keyword arguments to pass to the handler.
            name: Required. Stable string identifier for this listener. Forms part of the natural
                key ``(app_key, instance_name, name, topic)`` used for upsert deduplication across
                restarts. Omitting it entirely raises ``TypeError`` (no default value); passing an
                empty string raises ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Listener options (``once``, ``debounce``, ``throttle``, ``timeout``, ``timeout_disabled``,
                ``mode``, ``backpressure``, ``if_exists``). See `hassette.bus.options.Options` for each one.

        Returns:
            A subscription object. ``sub.cancel()`` removes the listener.
            ``sub.listener.db_id`` is set when the call returns.

        Raises:
            ListenerNameRequiredError: If ``name`` is an empty string.
            DuplicateListenerError: If a listener with the same ``(name, topic)`` is already
                registered and ``if_exists="error"`` (the default).
            ValueError: If ``if_exists="skip"`` and a listener with the same ``(name, topic)``
                exists but with a different configuration (the message lists the changed fields).
        """
        require_name(name, handler, topic)
        # Captured in the public def, where the user's frame is the caller; _on_internal threads it into
        # ListenerIdentity.source_location / registration_source for the DB record.
        source_location, registration_source = capture_registration_source()
        return self._on_internal(
            topic=topic,
            handler=handler,
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            entity_watch=None,
            source_location=source_location,
            registration_source=registration_source,
            **opts,
        )

    def _on_internal(
        self,
        *,
        topic: str,
        handler: "HandlerType",
        where: WhereClause = None,
        scope: "Sequence[Predicate]" = (),
        kwargs: Mapping[str, Any] | None = None,
        once: bool = False,
        debounce: float | None = None,
        throttle: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        backpressure: "BackpressurePolicy | str | None" = None,
        name: str | None = None,
        on_error: "BusErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        entity_watch: "EntityWatch | None" = None,
        source_location: str = "",
        registration_source: str | None = None,
    ) -> Subscription:
        """Private registration method carrying the full parameter set.

        ``mode=None`` means "not supplied" — it resolves to the tier-aware default (``parallel`` for framework
        listeners, ``single`` for app listeners). An explicit mode always wins.

        Called by on() (with entity_watch=None) and by _subscribe() (which
        builds EntityWatch from entity_id and its watch settings when entity_id is provided).

        source_location and registration_source are captured by the public method and
        threaded down here to populate ListenerIdentity.

        Builds all sub-structs (ListenerIdentity, ListenerOptions, HandlerInvoker)
        here and calls Listener.create() via the sub-struct path.

        The listener is routable when this method returns, and its db_id is set.
        """
        if (parent := self.parent) is None:
            raise RuntimeError("Bus requires a parent Resource for telemetry identity (app_key/source_tier)")
        source_tier = parent.source_tier
        if source_tier not in ("app", "framework"):
            raise ValueError(f"Invalid source_tier={source_tier!r} on {parent.class_name}")

        # Tier-aware default (see resolve_execution_mode): framework listeners default to ``parallel``;
        # app listeners default to ``single``.
        resolved_mode = resolve_execution_mode(mode, source_tier)

        handler_name = callable_name(handler)
        short_name = callable_short_name(handler)

        require_name(name, handler, topic)

        # Resolve instance_name once at registration so the executor hot path reads it off the
        # command instead of traversing app_handler per execution.
        instance_name = parent.instance_name

        identity = ListenerIdentity(
            owner_id=self.owner_id,
            app_key=parent.app_key,
            instance_name=instance_name,
            name=name,
            source_tier=source_tier,
            handler_name=handler_name,
            handler_short_name=short_name,
            source_location=source_location,
            registration_source=registration_source or "",
        )

        # An omitted policy resolves to the flat BLOCK default (no tier-awareness, unlike mode). A raw
        # string is coerced here so an invalid value raises a clear ValueError at registration time —
        # mirroring the mode coercion above and ListenerOptions.__post_init__.
        if backpressure is None:
            resolved_backpressure = BackpressurePolicy.BLOCK
        elif isinstance(backpressure, BackpressurePolicy):
            resolved_backpressure = backpressure
        else:
            try:
                resolved_backpressure = BackpressurePolicy(backpressure)
            except ValueError as exc:
                valid = ", ".join(repr(p.value) for p in BackpressurePolicy)
                raise ValueError(f"Invalid backpressure policy {backpressure!r}; must be one of {valid}") from exc

        options = ListenerOptions(
            once=once,
            debounce=debounce,
            throttle=throttle,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=resolved_mode,
            backpressure=resolved_backpressure,
        )

        invoker = HandlerInvoker.create(
            task_bucket=self.task_bucket,
            handler=handler,
            kwargs=kwargs,
            options=options,
            error_handler=on_error,
            app_error_handler_resolver=lambda: self._error_handler,
            clock=self.hassette.clock,
        )

        listener = Listener.create(
            topic=topic,
            identity=identity,
            options=options,
            invoker=invoker,
            where=where,
            scope=scope,
            entity_watch=entity_watch,
            logger=self.logger,
        )

        return self._resolve_and_register(listener, if_exists=if_exists)

    def _subscribe(
        self,
        *,
        log_label: str,
        topic: str,
        handler: "HandlerType",
        scope: list["Predicate"],
        filters: list["Predicate"] | None = None,
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        log_params: Mapping[str, Any] | None = None,
        immediate: bool = False,
        duration: float | None = None,
        entity_id: str | None = None,
        attribute: str | None = None,
        hold_preds: list["Predicate"] | None = None,
        name: str | None = None,
        on_error: "BusErrorHandlerType | None" = None,
        source_location: str = "",
        registration_source: str | None = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Common subscription tail: log, normalize where, delegate to _on_internal().

        ``scope`` holds the selection filters the registration method built (entity, domain, service, the default
        change filter); ``filters`` the caller's own filters other than ``where`` (``changed_from``, ``changed_to``,
        a passed ``changed=``). ``where`` joins ``filters``. Only a ``filters`` rejection is a near-miss.
        """
        if self.logger.isEnabledFor(logging.DEBUG):
            filtered = (
                {k: v for k, v in log_params.items() if v is not None and not isinstance(v, FalseySentinel)}
                if log_params
                else {}
            )
            params_str = ", ".join(f"{k}='{v}'" for k, v in filtered.items())

            self.logger.debug(
                "Subscribing to %s with %s - being handled by '%s'",
                log_label,
                params_str,
                callable_short_name(handler),
            )

        filters = list(filters or [])
        if where is not None:
            normalized_where = where if callable(where) else P.AllOf.ensure_iterable(where)
            filters.append(normalized_where)
            if hold_preds is not None:
                hold_preds = [*hold_preds, normalized_where]

        # Every entity-scoped (state or attribute) registration tracks its entity in an EntityWatch
        entity_watch: EntityWatch | None = None
        if entity_id:
            entity_watch = EntityWatch(
                entity_id=entity_id,
                duration=duration,
                immediate=immediate,
                attribute=attribute,
                hold_predicate=P.AllOf.ensure_iterable(hold_preds) if hold_preds else None,
            )

        sub = self._on_internal(
            topic=topic,
            handler=handler,
            scope=scope,
            where=filters or None,
            kwargs=kwargs,
            entity_watch=entity_watch,
            name=name,
            on_error=on_error,
            source_location=source_location,
            registration_source=registration_source,
            **opts,
        )
        # After registration succeeds, so a rejected registration never warns.
        if entity_id and name:
            warn_if_unknown_entity(self.logger, self.parent, self.hassette.state_proxy, entity_id, name)
        return sub

    async def wait_for(
        self,
        topic: str,
        *,
        where: WhereClause = None,
        timeout: float | None,
        name: str | None = None,
    ) -> "AnyEvent":
        """Wait for a single matching event, then return it.

        Must be awaited. Registers a one-shot listener before waiting begins, so only events dispatched *after*
        registration can resolve the wait — pre-existing state is never consulted.

        Args:
            topic: The event topic to wait for.
            where: Optional predicates to filter events, same semantics as `on()`.
            timeout: Seconds to wait before raising `asyncio.TimeoutError`. `None` disables
                the timeout — the wait persists until a match or listener removal.
            name: Optional stable name for the underlying listener. When omitted, a name is
                auto-generated from the future's identity (`_wait_for_<hex id>`).

        Returns:
            The `Event` that matched `topic` and `where`.

        Raises:
            asyncio.TimeoutError: If no matching event arrives within `timeout` seconds.
            asyncio.CancelledError: If the underlying listener is removed before a match
                (e.g. Bus shutdown, or explicit `Subscription.cancel()`/`remove_listener()`).
        """
        fut: asyncio.Future[AnyEvent] = self.hassette.loop.create_future()

        # Must be `async def`, not a plain sync `def` — a sync handler is dispatched through the
        # thread-pool executor, and `asyncio.Future.set_result()` is not safe to call off the
        # event loop thread. `async def` keeps dispatch on the loop thread.
        # Its qualified name is stored with each wait: see WAIT_FOR_HANDLER_METHOD before renaming it.
        async def _handler(event: "AnyEvent") -> None:
            if not fut.done():
                fut.set_result(event)

        resolved_name = name or f"_wait_for_{id(fut):x}"

        subscription = self._on_internal(
            topic=topic,
            handler=_handler,
            where=where,
            once=True,
            name=resolved_name,
        )

        listener_id = subscription.listener.listener_id
        self._wait_for_futures[listener_id] = fut
        self.hassette.bus_service.wait_for_started()

        if len(self._wait_for_futures) == WAIT_FOR_PENDING_WARNING_THRESHOLD:
            self.logger.warning(
                "Bus has %d pending wait_for futures (app_key=%s, instance=%s) — this may indicate a leak (e.g. a retry"
                " loop that never lets prior waits resolve or time out). Per-Bus count; BusService warns on the total",
                len(self._wait_for_futures),
                subscription.listener.identity.app_key,
                subscription.listener.identity.instance_name,
            )

        try:
            with without_dispatch_slot():
                event = await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError:
            self.logger.debug("wait_for on topic '%s' timed out after %s seconds", topic, timeout)
            raise
        else:
            self.logger.debug("wait_for on topic '%s' matched event %r", topic, event)
            return event
        finally:
            self._wait_for_futures.pop(listener_id, None)
            self.hassette.bus_service.wait_for_finished()
            if not subscription.listener.is_cancelled:
                subscription.cancel()
