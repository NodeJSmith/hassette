"""SimulationMixin — event simulation helpers for AppTestHarness.

The ``AppTestHarness`` mixin providing all ``simulate_*`` methods and the
``drain_task_bucket`` machinery.
"""

import asyncio
import math
import typing
from collections.abc import Mapping
from enum import Enum, auto
from typing import TYPE_CHECKING, Any, TypeVar

from hassette_wire import ResourceStatus

from hassette.events import (
    AnyEvent,
    CallServiceEvent,
    ComponentLoadedEvent,
    Event,
    HassetteMessageEvent,
    RawStateChangeEvent,
    ServiceRegisteredEvent,
)
from hassette.events.hassette import HassetteAppStateEvent, HassetteServiceEvent, HassetteSimpleEvent
from hassette.schemas.app_snapshots import NeedsRestartInfo
from hassette.testing._factories import (
    clock_stamp,
    create_call_service_event,
    create_component_loaded_event,
    create_hassette_message_event,
    create_homeassistant_started_event,
    create_service_registered_event,
    create_state_change_event,
)
from hassette.testing._harness_support import wait_tasks
from hassette.testing.exceptions import DrainTimeout
from hassette.types import Topic
from hassette.types.enums import ResourceRole

if TYPE_CHECKING:
    from hassette.app.app import App
    from hassette.testing._harness import HassetteHarness

DEFAULT_SIMULATE_TIMEOUT = 2.0

SimulatedEventT = TypeVar("SimulatedEventT", bound=Event[Any])


class HarnessPhase(Enum):
    """Where an ``AppTestHarness`` is in its single ``async with`` block; it only moves forward."""

    NOT_ENTERED = auto()
    """Not usable yet: the block hasn't been entered, or entry is still building the root and the app."""

    ARRANGING = auto()
    """The app is built but ``start_app()`` hasn't run: the test can seed what startup reads."""

    START_UNFINISHED = auto()
    """``start_app()`` raised, was cancelled, or is still running."""

    STARTED = auto()
    """``start_app()`` finished, and the app is under test."""

    CLOSED = auto()
    """The block began to exit, or entry failed."""


UNUSABLE_PHASE_MESSAGES = {
    HarnessPhase.NOT_ENTERED: "AppTestHarness is not active: use 'async with AppTestHarness(...) as harness'.",
    HarnessPhase.ARRANGING: "The app under test hasn't started: call 'await harness.start_app()' first.",
    HarnessPhase.START_UNFINISHED: (
        "The app under test isn't running: harness.start_app() failed or hasn't finished. "
        "Wait for it to finish; after a failure, build a new AppTestHarness."
    ),
    HarnessPhase.CLOSED: (
        "AppTestHarness is closed: its 'async with' block has ended or failed to start, and a harness works for one "
        "block only. Read what you need inside the block, or build a new AppTestHarness."
    ),
}
"""What to do about a harness in a phase that refuses the operation; ``STARTED`` passes every ``require_*`` check."""


def pending_app_tasks(harness: "HassetteHarness", app: "App") -> "list[asyncio.Task[Any]]":
    """The app's pending tasks: those in ``app.task_bucket``, and the running work in its ``Bus``'s bucket."""
    return [*app.task_bucket.pending_tasks(), *harness.bus_service.running_work(app.bus)]


async def wait_handlers_idle(harness: "HassetteHarness", deadline: float) -> bool:
    """Wait until every sent event's handlers, and the error handlers of failed callbacks, have finished.

    Returns:
        False if any is still running at ``deadline``. When it returns True, nothing has yielded since the check.
    """
    bus_service = harness.bus_service
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return False
        try:
            await bus_service.await_dispatch_idle(timeout=remaining)
        except TimeoutError:
            return False
        if not await wait_tasks(harness.mock_executor.pending_error_handlers(), deadline):
            return False
        # Re-checked together: an error handler can send an event whose handler fails in turn.
        if bus_service.is_dispatch_idle and not harness.mock_executor.pending_error_handlers():
            return True


def describe_handler_work(harness: "HassetteHarness") -> str:
    """Describe what ``wait_handlers_idle`` is waiting on, for timeout messages."""
    bus_service = harness.bus_service
    error_handler_names = [t.get_name() for t in harness.mock_executor.pending_error_handlers()]
    return (
        f"events in transit: {bus_service.dispatch_inbound_count}, "
        f"handler tasks running: {bus_service.dispatch_pending_count}, "
        f"error handlers running: {error_handler_names}"
    )


class SimulationMixin:
    """Mixin providing event simulation, drain mechanics and the phase checks for ``AppTestHarness``.

    Depends on the host providing ``_phase``, ``_harness`` and ``_app`` —
    declared as class-level annotations below, satisfied by ``AppTestHarness``.
    """

    # Provided by AppTestHarness; declared here for type narrowing within the mixin.
    _phase: HarnessPhase
    # Both are set in every phase from ARRANGING until teardown ends, so a phase check covers their None.
    _harness: "HassetteHarness | None"
    _app: "App | None"

    def require_phase(self, *allowed: HarnessPhase) -> None:
        """Raise a RuntimeError saying what to do unless the harness is in one of ``allowed``."""
        if self._phase not in allowed:
            raise RuntimeError(UNUSABLE_PHASE_MESSAGES[self._phase])

    def require_harness(self) -> "HassetteHarness":
        """Return the HassetteHarness, for an operation that works both before and after the app starts.

        Raises:
            RuntimeError: Outside the ``async with`` block, or when ``start_app()`` failed or hasn't finished.
        """
        self.require_phase(HarnessPhase.ARRANGING, HarnessPhase.STARTED)
        assert self._harness is not None
        return self._harness

    def require_started_app(self) -> "App":
        """Return the app under test, for an operation that does nothing useful until the app has started.

        Raises:
            RuntimeError: Outside the ``async with`` block, before ``start_app()``, or when it failed or hasn't
                finished.
        """
        self.require_phase(HarnessPhase.STARTED)
        assert self._app is not None
        return self._app

    @staticmethod
    def _validate_timeout(timeout: float) -> None:
        """Reject deadlines that cannot bound a simulation."""
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError(f"timeout must be finite and non-negative, got {timeout!r}.")

    async def simulate_event(
        self,
        event: SimulatedEventT,
        *,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> SimulatedEventT:
        # house-lint: ignore-next[HSL104] - user-facing docstrings repeat the drain contract in full
        """Send an arbitrary event through the bus and wait for triggered handlers.

        Escape hatch for event shapes the ``simulate_*`` helpers do not build, such
        as a ``HassetteAppStateEvent`` for an app other than the one under test.
        Prefer a dedicated ``simulate_*`` helper when one covers the event: it
        fills in harness context (seeded attributes, the app's own key) for you.

        Args:
            event: The event to dispatch. Listeners match it on topic and payload,
                as they would an event Hassette emitted itself.
            timeout: Maximum seconds to wait for handlers to complete.

        Returns:
            The same ``event`` object, returned after handlers have drained.

        Raises:
            ValueError: If timeout is non-finite or negative.
            RuntimeError: Outside the ``async with`` block, or before the app has started.
            DrainTimeout: If drain does not reach quiescence within ``timeout``.

        Note:
            A ``debounce=`` or ``duration=`` handler is not waited for, whatever the ``timeout``: call
            ``advance_time`` to fire it.
            See :meth:`drain_task_bucket` for details.
        """
        self._validate_timeout(timeout)
        harness = self.require_harness()
        self.require_started_app()

        await harness.hassette.send_event(event)
        await self.drain_task_bucket(timeout=timeout)
        return event

    async def simulate_state_change(
        self,
        entity_id: str,
        *,
        old_value: Any,
        new_value: Any,
        old_attrs: dict | None = None,
        new_attrs: dict | None = None,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> RawStateChangeEvent:
        """Create a state change event and send it through the bus.

        Waits for all triggered handlers to complete, with a configurable timeout.

        The new state is stamped with the harness clock's time, so repeated changes to one entity need no
        ``advance_time`` between them.

        When ``old_attrs`` or ``new_attrs`` is not provided, attributes are
        automatically merged from the StateProxy (populated by :meth:`set_state`).
        This means ``set_state`` + ``simulate_state_change`` compose naturally —
        seeded attributes appear in the event without needing to pass them again.

        Args:
            entity_id: The entity ID that changed.
            old_value: Previous state value.
            new_value: New state value.
            old_attrs: Previous attributes dict. If ``None``, uses attributes
                from the StateProxy (seeded via :meth:`set_state`).
            new_attrs: New attributes dict. If ``None``, uses attributes
                from the StateProxy (seeded via :meth:`set_state`).
            timeout: Maximum seconds to wait for handlers to complete.

        Returns:
            The dispatched ``RawStateChangeEvent``, returned after handlers have drained.

        Raises:
            DrainTimeout: If drain does not reach quiescence within ``timeout``.
        """
        self._validate_timeout(timeout)
        self.require_started_app()
        harness = self.require_harness()

        stored = harness.state_proxy.states.get(entity_id)

        # Merge seeded attributes from StateProxy when not explicitly provided.
        if old_attrs is None or new_attrs is None:
            existing_attrs: dict[str, Any] = dict(stored.get("attributes", {})) if stored is not None else {}
            if old_attrs is None:
                old_attrs = existing_attrs
            if new_attrs is None:
                new_attrs = dict(existing_attrs)

        event = create_state_change_event(
            entity_id=entity_id,
            old_value=old_value,
            new_value=new_value,
            old_attrs=old_attrs,
            new_attrs=new_attrs,
            timestamp=clock_stamp(harness.clock),
        )
        return await self.simulate_event(event, timeout=timeout)

    async def simulate_attribute_change(
        self,
        entity_id: str,
        attribute: str,
        *,
        old_value: Any,
        new_value: Any,
        state: str | None = None,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> RawStateChangeEvent:
        """Create an attribute change event and send it through the bus.

        Delegates to :meth:`simulate_state_change` with the same old/new state
        value, so ``on_state_change`` handlers for the same entity only fire if
        their ``changed`` predicate matches an unchanged-state event (e.g.,
        handlers registered with ``changed=False``).

        State value resolution order: explicit ``state`` arg, cached proxy value,
        ``"unknown"`` fallback. Call :meth:`set_state` first to avoid the fallback.

        Args:
            entity_id: The entity ID whose attribute changed.
            attribute: The attribute name.
            old_value: Previous attribute value.
            new_value: New attribute value.
            state: Explicit state value; if omitted, uses cached value or ``"unknown"``.
            timeout: Maximum seconds to wait for handlers to complete.

        Returns:
            The dispatched ``RawStateChangeEvent``, returned after handlers have drained.

        Raises:
            DrainTimeout: If drain does not reach quiescence within ``timeout``.
        """
        self._validate_timeout(timeout)
        self.require_started_app()
        harness = self.require_harness()

        # Read both state value and existing attributes from the proxy.
        # Lock-free read is safe: dict.get() is atomic in CPython, consistent
        # with StateProxy.get_state()'s documented lock-free read pattern.
        existing_attrs: dict[str, Any] = {}
        proxy_state: str = "unknown"

        raw = harness.state_proxy.states.get(entity_id)
        if raw is not None:
            proxy_state = raw["state"]
            existing_attrs = dict(raw.get("attributes", {}))

        current_state = state if state is not None else proxy_state

        return await self.simulate_state_change(
            entity_id,
            old_value=current_state,
            new_value=current_state,
            old_attrs={**existing_attrs, attribute: old_value},
            new_attrs={**existing_attrs, attribute: new_value},
            timeout=timeout,
        )

    async def simulate_call_service(
        self,
        domain: str,
        service: str,
        *,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
        **data: Any,
    ) -> CallServiceEvent:
        """Create a call_service event and send it through the bus.

        Args:
            domain: Service domain (e.g., "light").
            service: Service name (e.g., "turn_on").
            timeout: Maximum seconds to wait for handlers to complete.
            **data: Service call data.

        Returns:
            The dispatched ``CallServiceEvent``, returned after handlers have drained.

        Raises:
            DrainTimeout: If drain does not reach quiescence within ``timeout``.
        """
        event = create_call_service_event(domain=domain, service=service, service_data=data)
        return await self.simulate_event(event, timeout=timeout)

    async def simulate_component_loaded(
        self,
        component: str,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> ComponentLoadedEvent:
        """Create a component_loaded event and send it through the bus.

        Args:
            component: The component name (e.g., "mqtt", "zwave").
            timeout: Maximum seconds to wait for handlers to complete.

        Returns:
            The dispatched ``ComponentLoadedEvent``, returned after handlers have drained.

        Raises:
            ValueError: If timeout is non-finite or negative.
            DrainTimeout: If the drain does not reach quiescence within ``timeout``.
        """
        event = create_component_loaded_event(component)
        return await self.simulate_event(event, timeout=timeout)

    async def simulate_hassette_message(
        self,
        message: str,
        data: Mapping[str, Any] | None = None,
        *,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> HassetteMessageEvent:
        """Send a message as hass-hassette's ``hassette.send`` action would, and wait for handlers.

        Args:
            message: The message's ``name`` (e.g. "tracker_done").
            data: The message's ``data`` mapping. ``None`` sends ``{}``, as the action does when ``data`` is omitted.
            timeout: Maximum seconds to wait for handlers to complete.

        Returns:
            The dispatched ``HassetteMessageEvent``, returned after handlers have drained.

        Raises:
            ValueError: If timeout is non-finite or negative.
            DrainTimeout: If the drain does not reach quiescence within ``timeout``.
        """
        event = create_hassette_message_event(message, data)
        return await self.simulate_event(event, timeout=timeout)

    async def simulate_service_registered(
        self,
        domain: str,
        service: str,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> ServiceRegisteredEvent:
        """Create a service_registered event and send it through the bus.

        Args:
            domain: Service domain (e.g., "light").
            service: Service name (e.g., "turn_on").
            timeout: Maximum seconds to wait for handlers to complete.

        Returns:
            The dispatched ``ServiceRegisteredEvent``, returned after handlers have drained.

        Raises:
            DrainTimeout: If drain does not reach quiescence within ``timeout``.
        """
        event = create_service_registered_event(domain, service)
        return await self.simulate_event(event, timeout=timeout)

    async def simulate_hassette_service_status(
        self,
        resource_name: str,
        status: ResourceStatus,
        *,
        role: ResourceRole = ResourceRole.SERVICE,
        previous_status: ResourceStatus | None = None,
        exception: Exception | None = None,
        ready: bool = False,
        ready_phase: str | None = None,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> HassetteServiceEvent:
        # house-lint: ignore-next[HSL104] - user-facing docstrings repeat the drain contract in full
        """Create a Hassette service status event and send it through the bus.

        Args:
            resource_name: Name of the service (e.g., "WebSocketService").
            status: The new status of the service.
            role: The resource role. Defaults to ``ResourceRole.SERVICE``.
            previous_status: The previous status, if known.
            exception: An exception associated with the status change, if any.
            ready: Whether the service is ready. Defaults to ``False``.
            ready_phase: Human-readable description of the readiness phase, if any.
            timeout: Maximum seconds to wait for handlers to complete.

        Returns:
            The dispatched ``HassetteServiceEvent``, returned after handlers have drained.

        Raises:
            DrainTimeout: If drain does not reach quiescence within ``timeout``.

        Note:
            A ``debounce=`` or ``duration=`` handler is not waited for, whatever the ``timeout``: call
            ``advance_time`` to fire it.
            See :meth:`drain_task_bucket` for details.
        """
        event = HassetteServiceEvent.from_service_status(
            resource_name=resource_name,
            role=role,
            status=status,
            previous_status=previous_status,
            exception=exception,
            ready=ready,
            ready_phase=ready_phase,
        )
        return await self.simulate_event(event, timeout=timeout)

    async def simulate_hassette_service_ready(
        self,
        resource_name: str,
        *,
        ready_phase: str | None = None,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> HassetteServiceEvent:
        """Convenience: simulate a service reaching RUNNING status with ready=True.

        Delegates to :meth:`simulate_hassette_service_status`.

        Args:
            resource_name: Name of the service (e.g., "WebSocketService").
            ready_phase: Human-readable description of the readiness phase, if any.
            timeout: Maximum seconds to wait for handlers to complete.

        Returns:
            The dispatched ``HassetteServiceEvent``, returned after handlers have drained.

        Raises:
            DrainTimeout: If drain does not reach quiescence within ``timeout``.
        """
        return await self.simulate_hassette_service_status(
            resource_name,
            ResourceStatus.RUNNING,
            ready=True,
            ready_phase=ready_phase,
            timeout=timeout,
        )

    async def simulate_hassette_service_failed(
        self,
        resource_name: str,
        *,
        exception: Exception | None = None,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> HassetteServiceEvent:
        """Convenience: simulate a service reaching FAILED status.

        Delegates to :meth:`simulate_hassette_service_status`.

        Returns:
            The dispatched ``HassetteServiceEvent``, returned after handlers have drained.
        """
        return await self.simulate_hassette_service_status(
            resource_name, ResourceStatus.FAILED, exception=exception, timeout=timeout
        )

    async def simulate_hassette_service_crashed(
        self,
        resource_name: str,
        *,
        exception: Exception | None = None,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> HassetteServiceEvent:
        """Convenience: simulate a service reaching CRASHED status.

        Delegates to :meth:`simulate_hassette_service_status`.

        Returns:
            The dispatched ``HassetteServiceEvent``, returned after handlers have drained.
        """
        return await self.simulate_hassette_service_status(
            resource_name, ResourceStatus.CRASHED, exception=exception, timeout=timeout
        )

    async def simulate_hassette_service_started(
        self,
        resource_name: str,
        *,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> HassetteServiceEvent:
        """Convenience: simulate a service reaching RUNNING status.

        Delegates to :meth:`simulate_hassette_service_status`.

        Returns:
            The dispatched ``HassetteServiceEvent``, returned after handlers have drained.
        """
        return await self.simulate_hassette_service_status(resource_name, ResourceStatus.RUNNING, timeout=timeout)

    async def simulate_websocket_connected(
        self,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> HassetteSimpleEvent:
        # house-lint: ignore-next[HSL104] - user-facing docstrings repeat the drain contract in full
        """Create a websocket connected event and send it through the bus.

        For a lighter-weight alternative that marks the service ready and records a
        prior successful connection without dispatching a bus event, see
        ``mark_websocket_service_connected()`` in ``hassette.testing._ws_mocks``.

        Args:
            timeout: Maximum seconds to wait for handlers to complete.

        Returns:
            The dispatched ``HassetteSimpleEvent``, returned after handlers have drained.

        Raises:
            DrainTimeout: If drain does not reach quiescence within ``timeout``.

        Note:
            A ``debounce=`` or ``duration=`` handler is not waited for, whatever the ``timeout``: call
            ``advance_time`` to fire it.
            See :meth:`drain_task_bucket` for details.
        """
        event = HassetteSimpleEvent.from_topic(topic=Topic.HASSETTE_EVENT_WEBSOCKET_CONNECTED)
        return await self.simulate_event(event, timeout=timeout)

    async def simulate_websocket_disconnected(
        self,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> HassetteSimpleEvent:
        # house-lint: ignore-next[HSL104] - user-facing docstrings repeat the drain contract in full
        """Create a websocket disconnected event and send it through the bus.

        Args:
            timeout: Maximum seconds to wait for handlers to complete.

        Returns:
            The dispatched ``HassetteSimpleEvent``, returned after handlers have drained.

        Raises:
            DrainTimeout: If drain does not reach quiescence within ``timeout``.

        Note:
            A ``debounce=`` or ``duration=`` handler is not waited for, whatever the ``timeout``: call
            ``advance_time`` to fire it.
            See :meth:`drain_task_bucket` for details.
        """
        event = HassetteSimpleEvent.from_topic(topic=Topic.HASSETTE_EVENT_WEBSOCKET_DISCONNECTED)
        return await self.simulate_event(event, timeout=timeout)

    async def simulate_app_state_changed(
        self,
        status: ResourceStatus,
        *,
        previous_status: ResourceStatus | None = None,
        exception: Exception | None = None,
        needs_restart: NeedsRestartInfo | None = None,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> HassetteAppStateEvent:
        # house-lint: ignore-next[HSL104] - user-facing docstrings repeat the drain contract in full
        """Create an app state changed event and send it through the bus.

        Always emits for the harness's own app. To test a listener that reacts to
        another app's status, build a ``HassetteAppStateEvent`` for that app and
        pass it to :meth:`simulate_event`.

        Args:
            status: The new app status.
            previous_status: The previous status, if known.
            exception: An exception associated with the status change, if any.
            needs_restart: The needs-restart flag a FAILED change carries, if any.
            timeout: Maximum seconds to wait for handlers to complete.

        Returns:
            The dispatched ``HassetteAppStateEvent``, returned after handlers have drained.

        Raises:
            DrainTimeout: If drain does not reach quiescence within ``timeout``.

        Note:
            A ``debounce=`` or ``duration=`` handler is not waited for, whatever the ``timeout``: call
            ``advance_time`` to fire it.
            See :meth:`drain_task_bucket` for details.
        """
        self._validate_timeout(timeout)
        app = self.require_started_app()
        event = HassetteAppStateEvent.from_app_status(
            app_key=app.app_key,
            instance_name=app.instance_name,
            class_name=app.class_name,
            status=status,
            previous_status=previous_status,
            exception=exception,
            needs_restart=needs_restart,
        )
        return await self.simulate_event(event, timeout=timeout)

    async def simulate_app_running(
        self,
        *,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> HassetteAppStateEvent:
        """Convenience: simulate the app reaching RUNNING status.

        Delegates to :meth:`simulate_app_state_changed`.

        Returns:
            The dispatched ``HassetteAppStateEvent``, returned after handlers have drained.
        """
        return await self.simulate_app_state_changed(ResourceStatus.RUNNING, timeout=timeout)

    async def simulate_app_stopping(
        self,
        *,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> HassetteAppStateEvent:
        """Convenience: simulate the app reaching STOPPING status.

        Delegates to :meth:`simulate_app_state_changed`.

        Returns:
            The dispatched ``HassetteAppStateEvent``, returned after handlers have drained.
        """
        return await self.simulate_app_state_changed(ResourceStatus.STOPPING, timeout=timeout)

    async def simulate_homeassistant_restart(
        self,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> CallServiceEvent:
        """Convenience: simulate a homeassistant restart call_service event.

        Delegates to :meth:`simulate_call_service`.

        Returns:
            The dispatched ``CallServiceEvent``, returned after handlers have drained.
        """
        return await self.simulate_call_service("homeassistant", "restart", timeout=timeout)

    async def simulate_homeassistant_start(
        self,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> AnyEvent:
        """Convenience: simulate the ``homeassistant_started`` event Home Assistant sends when it finishes starting.

        Delegates to :meth:`simulate_event`.

        Returns:
            The dispatched event, returned after handlers have drained. Its ``payload.data`` is empty.
        """
        return await self.simulate_event(create_homeassistant_started_event(), timeout=timeout)

    async def simulate_homeassistant_stop(
        self,
        timeout: float = DEFAULT_SIMULATE_TIMEOUT,
    ) -> CallServiceEvent:
        """Convenience: simulate a homeassistant stop call_service event.

        Delegates to :meth:`simulate_call_service`.

        Returns:
            The dispatched ``CallServiceEvent``, returned after handlers have drained.
        """
        return await self.simulate_call_service("homeassistant", "stop", timeout=timeout)

    async def drain_task_bucket(self, *, timeout: float = DEFAULT_SIMULATE_TIMEOUT) -> None:
        """Wait until bus dispatch, error handlers and the app's tasks are jointly quiescent.

        Iterates: wait for bus dispatch and error handlers to go idle, wait for the app's pending tasks, re-check.
        Exits only when all are quiescent at once. Covers arbitrary-depth task chains (A→B→C), including the events
        an error handler sends. A task counts however a bus handler or its error handler started it: with
        ``self.task_bucket.spawn`` or with plain ``asyncio.create_task``. One that never ends times the drain out.

        The drain only waits. A handler or task failure doesn't raise here: the harness collects the app's
        failures for its whole life and raises them when the ``async with`` block exits.

        Args:
            timeout: Maximum seconds to wait.

        Raises:
            DrainTimeout: If the drain does not reach quiescence within ``timeout``. It names the tasks and error
                handlers still running.
            RuntimeError: Outside the ``async with`` block, or before the app has started.

        Note:
            A ``debounce=`` or ``duration=`` handler whose delay hasn't passed isn't running, so it is not waited
            for. The clock is frozen: call ``advance_time`` to fire it. Tasks a scheduled job or its
            error handler starts with plain ``asyncio.create_task`` are not waited for either, since they aren't in
            either of the app's buckets read here: start those with ``self.task_bucket.spawn``.
        """
        self._validate_timeout(timeout)
        app = self.require_started_app()
        harness = self.require_harness()

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout

        while True:
            # Step 1: wait for bus dispatch and the error handlers it spawned.
            if not await wait_handlers_idle(harness, deadline):
                self._raise_drain_timeout(timeout, harness, app)

            # Step 2: the app's own tasks.
            if not await wait_tasks(pending_app_tasks(harness, app), deadline):
                self._raise_drain_timeout(timeout, harness, app)

            # Step 3: wait again for handlers, which covers events the step-2 tasks sent
            # (await_dispatch_idle counts each from send_event).
            if not await wait_handlers_idle(harness, deadline):
                self._raise_drain_timeout(timeout, harness, app)

            # Step 4: exit condition: step 3 left the handlers idle with no yield since, so only the app's own
            # tasks can be pending.
            if not pending_app_tasks(harness, app):
                return

    def _raise_drain_timeout(self, timeout: float, harness: "HassetteHarness", app: "App") -> typing.NoReturn:
        """Raise a diagnostic DrainTimeout describing the outstanding handler work and app tasks.

        The task names cover ``app.task_bucket`` and the app's running bus work.

        Args:
            timeout: The drain timeout that elapsed.
            harness: The harness to query for outstanding handler work.
            app: The app whose tasks to query.

        Raises:
            DrainTimeout: Always.
        """
        task_names = [t.get_name() for t in pending_app_tasks(harness, app)]

        base = (
            f"AppTestHarness drain did not reach quiescence within {timeout}s "
            f"({describe_handler_work(harness)}, app tasks pending: {len(task_names)})"
        )
        if task_names:
            base += f"; pending task names: {task_names}"
        raise DrainTimeout(base)
