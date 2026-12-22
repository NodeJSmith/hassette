"""Named-event subscription shortcuts of :class:`~hassette.bus.bus.Bus`.

Each covers one Home Assistant or Hassette event. A shortcut that builds its own filters ends in
``_subscribe_named_event``; the rest call another ``Bus`` registration method with a value filled in.
"""

# house-lint: ignore-file[HSL104] - too many on_* delegates share one signature by design for per-copy pragmas

import typing
from collections.abc import Mapping
from typing import Any, Unpack

from hassette_wire import ResourceStatus

from hassette.event_handling import predicates as P
from hassette.event_handling.accessors import get_path
from hassette.types import Topic
from hassette.types.types import WhereClause
from hassette.utils.source_capture import capture_registration_source

from .listeners import Subscription
from .options import Options
from .validation import require_name

if typing.TYPE_CHECKING:
    from collections.abc import Sequence

    from hassette.types import ChangeType, HandlerType, Predicate
    from hassette.types.types import BusErrorHandlerType


class BusEventShortcutsMixin:
    """Named-event shortcuts on :class:`~hassette.bus.bus.Bus`."""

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
            """Type-checking stub for :meth:`Bus.on`, which subscribes to a raw topic."""
            ...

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
            """Type-checking stub for :meth:`Bus.on_call_service`, which subscribes to service calls."""
            ...

    def _subscribe_named_event(
        self,
        *,
        log_label: str,
        topic: Topic,
        handler: "HandlerType",
        scope: list["Predicate"],
        filter_params: Mapping[str, Any],
        where: WhereClause,
        kwargs: Mapping[str, Any] | None,
        name: str,
        on_error: "BusErrorHandlerType | None",
        **opts: Unpack[Options],
    ) -> Subscription:
        """Register a named-event shortcut that built its own ``scope`` predicates.

        ``filter_params`` are the shortcut's own filter arguments, for the debug log.

        Must stay a plain ``def`` that the public method calls directly: the source capture walks the
        stack for the caller's frame, which has to still be on it.
        """
        require_name(name, handler, str(topic))
        source_location, registration_source = capture_registration_source()
        return self._subscribe(
            log_label=log_label,
            topic=topic,
            handler=handler,
            scope=scope,
            where=where,
            kwargs=kwargs,
            log_params={**filter_params, "where": where},
            name=name,
            on_error=on_error,
            source_location=source_location,
            registration_source=registration_source,
            **opts,
        )

    def on_component_loaded(
        self,
        component: str | None = None,
        *,
        handler: "HandlerType",
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to component loaded events.

        The listener is routable, and ``sub.listener.db_id`` set, when the call returns.

        Args:
            component: The component to filter load events (e.g., "light").
            handler: The function to call when the event matches.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Stable name for this listener. Required on all DB-registered listeners.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        preds: list[Predicate] = []

        if component is not None:
            preds.append(P.ValueIs(source=get_path("payload.data.component"), condition=component))

        return self._subscribe_named_event(
            log_label="component_loaded",
            topic=Topic.HASS_EVENT_COMPONENT_LOADED,
            handler=handler,
            scope=preds,
            filter_params={"component": component},
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )

    def on_service_registered(
        self,
        domain: str | None = None,
        service: str | None = None,
        *,
        handler: "HandlerType",
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to service registered events.

        The listener is routable, and ``sub.listener.db_id`` set, when the call returns.

        Args:
            domain: The domain to filter service registrations (e.g., "light").
            service: The service to filter service registrations (e.g., "turn_on").
            handler: The function to call when the event matches.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Stable name for this listener. Required on all DB-registered listeners.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        preds: list[Predicate] = []

        if domain is not None:
            preds.append(P.DomainMatches(domain))

        if service is not None:
            preds.append(P.ServiceMatches(service))

        return self._subscribe_named_event(
            log_label="service_registered",
            topic=Topic.HASS_EVENT_SERVICE_REGISTERED,
            handler=handler,
            scope=preds,
            filter_params={"domain": domain, "service": service},
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )

    def on_hassette_message(
        self,
        message: str | None = None,
        *,
        handler: "HandlerType",
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to messages sent with the hass-hassette integration's ``hassette.send`` action.

        A dashboard button, script or automation runs ``hassette.send`` with a ``name`` and an optional
        ``data`` mapping. Annotate the handler's parameter as ``D.MessageData[T]`` to receive ``data``
        validated into ``T``.

        The listener is routable, and ``sub.listener.db_id`` set, when the call returns.

        Args:
            message: Only messages sent with this ``name`` (e.g. ``"tracker_done"``). ``None`` matches every message.
            handler: The function to call when the event matches.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Stable name for this listener. Required on all DB-registered listeners.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        preds: list[Predicate] = []

        if message is not None:
            # payload.data is the HassetteMessagePayload; its .name is the message's name.
            preds.append(P.ValueIs(source=get_path("payload.data.name"), condition=message))

        return self._subscribe_named_event(
            log_label="hassette_message",
            topic=Topic.HASS_EVENT_HASSETTE_MESSAGE,
            handler=handler,
            scope=preds,
            filter_params={"message": message},
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )

    def on_homeassistant_restart(
        self,
        *,
        handler: "HandlerType",
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to Home Assistant restart events.

        Args:
            handler: The function to call when the event matches.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Required. Stable name for this listener. Omitting it entirely raises
                ``TypeError`` (no default value); passing an empty string raises
                ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        return self.on_call_service(
            domain="homeassistant",
            service="restart",
            handler=handler,
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )

    def on_homeassistant_start(
        self,
        *,
        handler: "HandlerType",
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to Home Assistant start events.

        Args:
            handler: The function to call when the event matches.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Required. Stable name for this listener. Omitting it entirely raises
                ``TypeError`` (no default value); passing an empty string raises
                ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        return self.on_call_service(
            domain="homeassistant",
            service="start",
            handler=handler,
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )

    def on_homeassistant_stop(
        self,
        *,
        handler: "HandlerType",
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to Home Assistant stop events.

        Args:
            handler: The function to call when the event matches.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Required. Stable name for this listener. Omitting it entirely raises
                ``TypeError`` (no default value); passing an empty string raises
                ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        return self.on_call_service(
            domain="homeassistant",
            service="stop",
            handler=handler,
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )

    def on_hassette_service_status(
        self,
        status: ResourceStatus | None = None,
        *,
        handler: "HandlerType",
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to hassette service status events.

        The listener is routable, and ``sub.listener.db_id`` set, when the call returns.

        Args:
            status: The status to filter events (e.g., ResourceStatus.RUNNING).
            handler: The function to call when the event matches.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Required. A stable string identifier for this listener. Forms part of the
                natural key ``(app_key, instance_name, name, topic)`` used for upsert deduplication across restarts.
                Omitting it entirely raises ``TypeError`` (no default value); passing an empty string raises
                ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        preds: list[Predicate] = []

        if status is not None:
            preds.append(P.ValueIs(source=get_path("payload.data.status"), condition=status))

        return self._subscribe_named_event(
            log_label="hassette.service_status",
            topic=Topic.HASSETTE_EVENT_SERVICE_STATUS,
            handler=handler,
            scope=preds,
            filter_params={"status": status},
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )

    def on_hassette_service_failed(
        self,
        *,
        handler: "HandlerType",
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to hassette service failed events.

        Args:
            handler: The function to call when the event matches.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Required. A stable string identifier for this listener. Forms part of the
                natural key ``(app_key, instance_name, name, topic)`` used for upsert deduplication across restarts.
                Omitting it entirely raises ``TypeError`` (no default value); passing an empty string raises
                ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        return self.on_hassette_service_status(
            status=ResourceStatus.FAILED,
            handler=handler,
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )

    def on_hassette_service_crashed(
        self,
        *,
        handler: "HandlerType",
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to hassette service crashed events.

        Args:
            handler: The function to call when the event matches.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Required. Stable name for this listener. Omitting it entirely raises
                ``TypeError`` (no default value); passing an empty string raises
                ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        return self.on_hassette_service_status(
            status=ResourceStatus.CRASHED,
            handler=handler,
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )

    def on_hassette_service_started(
        self,
        *,
        handler: "HandlerType",
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to hassette service started events.

        Args:
            handler: The function to call when the event matches.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Required. Stable name for this listener. Omitting it entirely raises
                ``TypeError`` (no default value); passing an empty string raises
                ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        return self.on_hassette_service_status(
            status=ResourceStatus.RUNNING,
            handler=handler,
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )

    def on_websocket_connected(
        self,
        *,
        handler: "HandlerType",
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to websocket connected events.

        Args:
            handler: The function to call when the event matches.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Required. Stable name for this listener. Omitting it entirely raises
                ``TypeError`` (no default value); passing an empty string raises
                ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        return self.on(
            topic=Topic.HASSETTE_EVENT_WEBSOCKET_CONNECTED,
            handler=handler,
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )

    def on_websocket_disconnected(
        self,
        *,
        handler: "HandlerType",
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to websocket disconnected events.

        Args:
            handler: The function to call when the event matches.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Required. Stable name for this listener. Omitting it entirely raises
                ``TypeError`` (no default value); passing an empty string raises
                ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        return self.on(
            topic=Topic.HASSETTE_EVENT_WEBSOCKET_DISCONNECTED,
            handler=handler,
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )

    def on_app_state_changed(
        self,
        *,
        handler: "HandlerType",
        app_key: str | None = None,
        status: ResourceStatus | None = None,
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to app instance state change events.

        The listener is routable, and ``sub.listener.db_id`` set, when the call returns.

        Args:
            handler: The function to call when the event matches.
            app_key: Filter events for a specific app key.
            status: Filter events for a specific status.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Stable name for this listener. Required on all DB-registered listeners.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        preds: list[Predicate] = []

        if app_key is not None:
            preds.append(P.ValueIs(source=get_path("payload.data.app_key"), condition=app_key))

        if status is not None:
            preds.append(P.ValueIs(source=get_path("payload.data.status"), condition=status))

        return self._subscribe_named_event(
            log_label="app_state_changed",
            topic=Topic.HASSETTE_EVENT_APP_STATE_CHANGED,
            handler=handler,
            scope=preds,
            filter_params={"app_key": app_key, "status": status},
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )

    def on_app_running(
        self,
        *,
        handler: "HandlerType",
        app_key: str | None = None,
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to app instances reaching RUNNING status.

        Args:
            handler: The function to call when the event matches.
            app_key: Filter events for a specific app key.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Required. Stable name for this listener. Omitting it entirely raises
                ``TypeError`` (no default value); passing an empty string raises
                ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        return self.on_app_state_changed(
            handler=handler,
            app_key=app_key,
            status=ResourceStatus.RUNNING,
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )

    def on_app_stopping(
        self,
        *,
        handler: "HandlerType",
        app_key: str | None = None,
        where: WhereClause = None,
        kwargs: Mapping[str, Any] | None = None,
        name: str,
        on_error: "BusErrorHandlerType | None" = None,
        **opts: Unpack[Options],
    ) -> Subscription:
        """Subscribe to app instances entering STOPPING status.

        Args:
            handler: The function to call when the event matches.
            app_key: Filter events for a specific app key.
            where: Additional predicates to filter events.
            kwargs: Keyword arguments to pass to the handler.
            name: Required. Stable name for this listener. Omitting it entirely raises
                ``TypeError`` (no default value); passing an empty string raises
                ``ListenerNameRequiredError`` at call time.
            on_error: Optional per-listener error handler.
            **opts: Additional options like `once`, `debounce`, `throttle`, `mode`, and `backpressure`.

        Returns:
            A subscription object that can be used to manage the listener.
        """
        return self.on_app_state_changed(
            handler=handler,
            app_key=app_key,
            status=ResourceStatus.STOPPING,
            where=where,
            kwargs=kwargs,
            name=name,
            on_error=on_error,
            **opts,
        )
