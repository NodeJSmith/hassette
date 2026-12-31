"""RuntimeQueryService bus subscriptions, exercised through a real harness Bus.

Calling a handler directly cannot catch a wrong topic, a dropped registration, or a broken
``where=`` filter in on_initialize(); these tests dispatch real events instead.
"""

import asyncio
import contextlib
import typing

import pytest

from hassette.core.runtime_query_service import RuntimeQueryService
from hassette.events.hassette import HassetteSimpleEvent
from hassette.resources.base import Resource
from hassette.resources.lifecycle import handle_running
from hassette.testing import wait_for
from hassette.types.enums import ResourceRole, Topic

if typing.TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from hassette import HassetteConfig
    from hassette.testing import HassetteHarness


class ServiceProbe(Resource):
    """Stands in for one of the root's own services."""


class NestedProbe(Resource):
    """Stands in for a resource that an app or a service owns."""


class AppProbe(Resource):
    """Stands in for an app instance."""

    role = ResourceRole.APP


@contextlib.asynccontextmanager
async def initialized_runtime(
    harness: "HassetteHarness",
) -> "AsyncIterator[tuple[RuntimeQueryService, list[dict]]]":
    """Run a RuntimeQueryService's real on_initialize() against a harness Bus, recording broadcasts.

    Lets a test exercise the bus subscriptions on_initialize() registers (topic and ``where=``
    filter), which calling a handler directly cannot detect. Broadcasts are captured through a
    real WS client queue, so the real ``put_to_clients()`` path runs. The harness config needs
    ``web_api.run=True``: on_initialize() returns early without subscribing otherwise.
    """
    svc = RuntimeQueryService(harness.hassette)
    queue = await svc.register_ws_client()
    broadcast_calls: list[dict] = []

    async def drain() -> None:
        while isinstance(msg := await queue.get(), dict):
            broadcast_calls.append(msg)

    await svc.on_initialize()
    drain_task = asyncio.create_task(drain())
    try:
        yield svc, broadcast_calls
    finally:
        # on_shutdown() sends every WS client queue a SHUTDOWN signal, which ends drain().
        await svc.on_shutdown()
        await asyncio.wait_for(drain_task, timeout=5)


class TestSubscriptionWiring:
    @pytest.mark.parametrize(
        ("topic", "listener", "message_type"),
        [
            (Topic.HASSETTE_EVENT_APP_LOAD_COMPLETED, "on_apps_changed", "apps_changed"),
            (Topic.HASSETTE_EVENT_CONFIG_READ, "on_config_read", "config_read"),
        ],
    )
    async def test_on_initialize_wires_refetch_signals_to_broadcast(
        self,
        hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
        test_config_class: "type[HassetteConfig]",
        unused_tcp_port_factory: "Callable[[], int]",
        topic: Topic,
        listener: str,
        message_type: str,
    ) -> None:
        """The bus subscription registered in on_initialize() actually routes each topic to its broadcast.

        Unlike the direct-call test in test_runtime_query_service.py, this exercises the real
        registration on a real Bus -- it would catch a wrong topic constant or a dropped
        registration in on_initialize(), neither of which invoking on_apps_changed() directly
        can detect. Builds its own config (rather than the shared session-scoped `test_config`
        fixture) with `web_api.run=True`, since `on_initialize()` returns early without
        registering anything when the web API is disabled -- `TestConfig`'s default -- and
        mutating the shared fixture's config in place would leak into every other test in the
        session.
        """
        config = test_config_class(web_api={"port": unused_tcp_port_factory(), "run": True})

        async with (
            hassette_harness(config) as harness,
            initialized_runtime(harness) as (svc, broadcast_calls),
        ):
            listener_names = {sub.listener.identity.name for sub in svc._subscriptions}
            assert f"hassette.rqs.{listener}" in listener_names
            await harness.hassette.send_event(HassetteSimpleEvent.from_topic(topic=topic))
            await wait_for(
                lambda: any(call["type"] == message_type for call in broadcast_calls),
                desc=f"{message_type} broadcast",
            )

        signals = [call for call in broadcast_calls if call["type"] == message_type]
        assert len(signals) == 1
        assert signals[0]["data"] == {}

    async def test_service_status_covers_only_the_roots_own_services(
        self,
        hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
        test_config_class: "type[HassetteConfig]",
        unused_tcp_port_factory: "Callable[[], int]",
    ) -> None:
        """Regression test for #1666 and #2938: only the services the Diagnostics page lists reach it.

        Every resource emits service_status, and the page matches them to its services by class name. An app
        or a service has a ``Bus`` of its own, whose transitions would overwrite the framework ``Bus``.
        """
        config = test_config_class(web_api={"port": unused_tcp_port_factory(), "run": True})

        async with (
            hassette_harness(config) as harness,
            initialized_runtime(harness) as (svc, broadcast_calls),
        ):
            hassette = harness.hassette
            broadcast_calls.clear()

            await handle_running(NestedProbe(hassette, parent=svc))
            await handle_running(AppProbe(hassette, parent=svc))
            await handle_running(ServiceProbe(hassette, parent=hassette))
            await hassette.bus_service.await_dispatch_idle()

        names = {call["data"]["resource_name"] for call in broadcast_calls if call["type"] == "service_status"}
        assert names & {"NestedProbe", "AppProbe", "ServiceProbe"} == {"ServiceProbe"}
