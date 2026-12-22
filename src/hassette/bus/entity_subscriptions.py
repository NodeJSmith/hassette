"""State, attribute and service-call subscription methods of :class:`~hassette.bus.bus.Bus`."""

# house-lint: ignore-file[HSL104] - too many on_* delegates share one signature by design for per-copy pragmas

import typing
from collections.abc import Mapping
from typing import Any, Unpack

from hassette.const import NOT_PROVIDED, FalseySentinel
from hassette.event_handling import predicates as P
from hassette.types import ComparisonCondition, Topic
from hassette.types.types import WhereClause
from hassette.utils.func_utils import callable_short_name
from hassette.utils.source_capture import capture_registration_source

from .entity_registration import build_attr_preds, build_state_preds, reject_glob_only_options
from .listeners import Subscription
from .options import Options
from .validation import require_name

if typing.TYPE_CHECKING:
    import logging
    from collections.abc import Sequence

    from hassette.types import ChangeType, HandlerType, Predicate
    from hassette.types.types import BusErrorHandlerType


class BusEntitySubscriptionsMixin:
    """State, attribute and service-call subscriptions on :class:`~hassette.bus.bus.Bus`."""

    # Provided by Resource; declared here for type narrowing within the mixin.
    logger: "logging.Logger"

    if typing.TYPE_CHECKING:

        def _subscribe(
            self,
            *,
            log_label: str,
            topic: str,
            handler: "HandlerType",
            scope: "list[Predicate]",
            filters: "list[Predicate] | None" = None,
            where: WhereClause = None,
            kwargs: Mapping[str, Any] | None = None,
            log_params: Mapping[str, Any] | None = None,
            immediate: bool = False,
            duration: float | None = None,
            entity_id: str | None = None,
            attribute: str | None = None,
            hold_preds: "list[Predicate] | None" = None,
            name: str | None = None,
            on_error: "BusErrorHandlerType | None" = None,
            source_location: str = "",
            registration_source: str | None = None,
            **opts: Unpack[Options],
        ) -> Subscription:
            """Type-checking stub for :meth:`Bus._subscribe`, the tail every filtered registration ends in."""
            ...

    @staticmethod
    def _normalize_service_where(
        preds: list["Predicate"],
        where: "Predicate | Sequence[Predicate] | Mapping[str, ChangeType] | None",
    ) -> None:
        """Normalize on_call_service's Mapping-aware where clause into predicates."""
        if where is None:
            return

        if isinstance(where, Mapping):
            preds.append(P.ServiceDataWhere(where))
        elif callable(where):
            preds.append(where)
        else:
            mappings = [w for w in where if isinstance(w, Mapping)]
            other = [w for w in where if not isinstance(w, Mapping)]

            preds.extend(P.ServiceDataWhere(w) for w in mappings)

            if other:
                preds.append(P.AllOf.ensure_iterable(other))

    def on_state_change(
        self,
        entity_id: str,
        *,
        handler: "HandlerType",
        changed: "bool | ComparisonCondition | FalseySentinel" = NOT_PROVIDED,
        changed_from: "ChangeType" = NOT_PROVIDED,
        changed_to: "ChangeType" = NOT_PROVIDED,
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        immediate: bool = False,
        duration: float | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to state changes for a specific entity.

        The listener is routable, and ``sub.listener.db_id`` set, when the call returns.

        Args:
            entity_id: The entity ID to filter events for (e.g., "media_player.living_room_speaker").
            handler: The function to call when the event matches.
            changed: Whether to filter only events where the state changed. If a ComparisonCondition is provided, it
                will be used to compare the old and new state values. Omitted, it behaves as ``True``, but its
                rejections aren't recorded as near-misses; pass it explicitly to record them.
            changed_from: A value or callable that will be used to filter state changes *from* this value.
            changed_to: A value or callable that will be used to filter state changes *to* this value.
            where: Additional predicates to filter events (e.g. ValueIs) or custom callables. These will receive the
                full event for evaluation.
            kwargs: Keyword arguments to pass to the handler.
            immediate: Whether to fire once with the current state on registration, then on every subsequent change.
                Not supported with glob patterns.
            duration: Fire only after the state has held for this many seconds continuously.
                Not supported with glob patterns.
            name: Required. A stable string identifier for this listener. Forms part of the natural
                key ``(app_key, instance_name, name, topic)`` used for upsert deduplication across
                restarts. Omitting it entirely raises ``TypeError`` (no default value); passing an
                empty string raises ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Additional options. Accepts ``once``, ``debounce``, ``throttle``, ``timeout``,
                ``timeout_disabled``, ``if_exists``, ``mode``, and ``backpressure``.

                ``mode`` controls overlap behavior when a trigger fires while a prior invocation
                is still running: ``"single"`` drops the re-fire (the default for app handlers),
                ``"restart"`` cancels and replaces, ``"queued"`` serializes in arrival order
                (bounded at 10 pending), ``"parallel"`` runs concurrently. When omitted, the
                tier-aware default applies: ``"single"`` for app handlers, ``"parallel"`` for
                framework-internal listeners. An explicit ``mode=`` always wins. Suppressed
                (``single``) and dropped (``queued`` cap) events log at DEBUG only.
                Suppressed/dropped counts are live-only diagnostics, reset on restart.
                See `Execution Modes <https://hassette.dev/core-concepts/bus/execution-modes/>`_.

                ``backpressure`` controls what this listener does when the dispatch concurrency
                semaphore is saturated: ``"block"`` (default) waits for a dispatch slot
                before invoking the handler; ``"drop_newest"`` skips the event immediately rather than waiting. It gates
                at the dispatch acquire point (global bus saturation), orthogonal to
                ``mode``/``debounce``/``throttle``.

        Returns:
            A subscription object. ``sub.listener.db_id`` is set when the call returns. ``sub.cancel()``
            removes the listener from routing.

        Raises:
            ListenerNameRequiredError: If ``name`` is an empty string.
            DuplicateListenerError: If a listener with the same ``(name, topic)`` is already
                registered on this bus in the current session and ``if_exists="error"`` (the default).
        """
        # Synchronous validation runs before the handle is constructed (design Edge Cases).
        require_name(name, handler, f"{Topic.HASS_EVENT_STATE_CHANGED!s}.{entity_id}")
        reject_glob_only_options(entity_id, immediate=immediate, duration=duration)

        preds, filters, hold_preds = build_state_preds(
            entity_id, changed=changed, changed_from=changed_from, changed_to=changed_to
        )

        # Captured in the public def, where the user's frame is the caller.
        source_location, registration_source = capture_registration_source()
        return self._subscribe(
            log_label=f"entity '{entity_id}'",
            topic=f"{Topic.HASS_EVENT_STATE_CHANGED!s}.{entity_id}",
            handler=handler,
            scope=preds,
            filters=filters,
            where=where,
            kwargs=kwargs,
            log_params={"changed": changed, "changed_from": changed_from, "changed_to": changed_to, "where": where},
            immediate=immediate,
            duration=duration,
            entity_id=entity_id,
            hold_preds=hold_preds if duration is not None else None,
            name=name,
            on_error=on_error,
            source_location=source_location,
            registration_source=registration_source,
            **opts,
        )

    def on_attribute_change(
        self,
        entity_id: str,
        attr: str,
        *,
        handler: "HandlerType",
        changed: "bool | ComparisonCondition | FalseySentinel" = NOT_PROVIDED,
        changed_from: "ChangeType" = NOT_PROVIDED,
        changed_to: "ChangeType" = NOT_PROVIDED,
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        immediate: bool = False,
        duration: float | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to state change events for a specific entity's attribute.

        The listener is routable, and ``sub.listener.db_id`` set, when the call returns.

        Args:
            entity_id: The entity ID to filter events for (e.g., "media_player.living_room_speaker").
            attr: The attribute name to filter changes on (e.g., "volume").
            handler: The function to call when the event matches.
            changed: Whether to filter only events where the attribute changed. If a ComparisonCondition is provided,
                it will be used to compare the old and new attribute values. Omitted, it behaves as ``True``, but
                its rejections aren't recorded as near-misses; pass it explicitly to record them.
            changed_from: A value or callable that will be used to filter attribute changes *from* this value.
            changed_to: A value or callable that will be used to filter attribute changes *to* this value.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            immediate: Whether to fire once with the current attribute value on registration, then on every
                subsequent change. Not supported with glob patterns.
            duration: Fire only after the attribute has held the value for this many seconds continuously.
                Not supported with glob patterns.
            name: Required. Stable string identifier. Omitting it entirely raises ``TypeError``
                (no default value); passing an empty string raises ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Additional options. Accepts ``once``, ``debounce``, ``throttle``, ``timeout``,
                ``timeout_disabled``, ``if_exists``, ``mode``, and ``backpressure``.

                ``mode`` controls overlap behavior when a trigger fires while a prior invocation
                is still running: ``"single"`` drops the re-fire (the default for app handlers),
                ``"restart"`` cancels and replaces, ``"queued"`` serializes in arrival order (bounded at 10 pending),
                ``"parallel"`` runs concurrently. Suppressed/dropped counts are live-only diagnostics, reset on restart.

                ``backpressure`` controls what this listener does when the dispatch concurrency
                semaphore is saturated: ``"block"`` (default) waits for a dispatch slot
                before invoking the handler; ``"drop_newest"`` skips the event immediately rather than waiting. It gates
                at the dispatch acquire point (global bus saturation), orthogonal to
                ``mode``/``debounce``/``throttle``.

        Returns:
            A subscription object. ``sub.listener.db_id`` is set when the call returns.

        Raises:
            ListenerNameRequiredError: If ``name`` is an empty string.
            DuplicateListenerError: If a listener with the same ``(name, topic)`` is already
                registered and ``if_exists="error"`` (the default).
        """
        # Synchronous validation runs before the handle is constructed (design Edge Cases).
        require_name(name, handler, f"{Topic.HASS_EVENT_STATE_CHANGED!s}.{entity_id}[{attr}]")
        reject_glob_only_options(entity_id, immediate=immediate, duration=duration)

        if changed is not NOT_PROVIDED and not changed:
            self.logger.warning(
                (
                    "Handler '%s' - attribute change subscription "
                    "will fire on every change event for '%s' due to 'changed=False'. "
                    "Consider using `on_state_change` with 'changed=False' instead for clarity."
                ),
                callable_short_name(handler),
                entity_id,
            )

        preds, filters, hold_preds = build_attr_preds(
            entity_id, attr, changed=changed, changed_from=changed_from, changed_to=changed_to
        )

        source_location, registration_source = capture_registration_source()
        return self._subscribe(
            log_label=f"entity '{entity_id}' attribute '{attr}'",
            topic=f"{Topic.HASS_EVENT_STATE_CHANGED!s}.{entity_id}",
            handler=handler,
            scope=preds,
            filters=filters,
            where=where,
            kwargs=kwargs,
            log_params={"changed": changed, "changed_from": changed_from, "changed_to": changed_to, "where": where},
            immediate=immediate,
            duration=duration,
            entity_id=entity_id,
            hold_preds=hold_preds if duration is not None else None,
            attribute=attr,
            name=name,
            on_error=on_error,
            source_location=source_location,
            registration_source=registration_source,
            **opts,
        )

    def on_call_service(
        self,
        domain: str | None = None,
        service: str | None = None,
        *,
        handler: "HandlerType",
        where: "Predicate | Sequence[Predicate] | Mapping[str, ChangeType] | None" = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to service call events.

        The listener is routable, and ``sub.listener.db_id`` set, when the call returns.

        Args:
            domain: The domain to filter service calls (e.g., "light").
            service: The service to filter service calls (e.g., "turn_on").
            handler: The function to call when the event matches.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Required. Stable string identifier for this listener. Omitting it entirely
                raises ``TypeError`` (no default value); passing an empty string raises
                ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Additional options. Accepts ``once``, ``debounce``, ``throttle``, ``timeout``,
                ``timeout_disabled``, ``if_exists``, ``mode``, and ``backpressure``.

                ``mode`` controls overlap behavior when a trigger fires while a prior invocation
                is still running: ``"single"`` drops the re-fire (the default for app handlers),
                ``"restart"`` cancels and replaces, ``"queued"`` serializes in arrival order (bounded at 10 pending),
                ``"parallel"`` runs concurrently. Suppressed/dropped counts are live-only diagnostics, reset on restart.

                ``backpressure`` controls what this listener does when the dispatch concurrency
                semaphore is saturated: ``"block"`` (default) waits for a dispatch slot
                before invoking the handler; ``"drop_newest"`` skips the event immediately rather than waiting. It gates
                at the dispatch acquire point (global bus saturation), orthogonal to
                ``mode``/``debounce``/``throttle``.

        Returns:
            A subscription object. ``sub.listener.db_id`` is set when the call returns.

        Raises:
            ListenerNameRequiredError: If ``name`` is an empty string.
            DuplicateListenerError: If a listener with the same ``(name, topic)`` is already
                registered and ``if_exists="error"`` (the default).
        """
        require_name(name, handler, str(Topic.HASS_EVENT_CALL_SERVICE))
        preds: list[Predicate] = []
        if domain is not None:
            preds.append(P.DomainMatches(domain))

        if service is not None:
            preds.append(P.ServiceMatches(service))

        filters: list[Predicate] = []
        self._normalize_service_where(filters, where)

        source_location, registration_source = capture_registration_source()
        return self._subscribe(
            log_label="call_service",
            topic=Topic.HASS_EVENT_CALL_SERVICE,
            handler=handler,
            scope=preds,
            filters=filters,
            where=None,
            kwargs=kwargs,
            log_params={"domain": domain, "service": service, "where": where},
            name=name,
            on_error=on_error,
            source_location=source_location,
            registration_source=registration_source,
            **opts,
        )
