"""Reset utilities for test fixtures.

Provides functions to reset Resource state between tests, enabling module-scoped
fixtures without test pollution.
"""

from typing import TYPE_CHECKING

from hassette.core.app_lifecycle.common import AppAdmissionMode
from hassette.testing.config import WAIT_FOR_READY_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from hassette.bus.bus import Bus
    from hassette.config.classes import AppManifest
    from hassette.core.app_lifecycle.handler import AppHandler
    from hassette.core.state_proxy import StateProxy
    from hassette.scheduler.scheduler import Scheduler
    from hassette.testing._harness_resources import HarnessIntegrationService


async def reset_state_proxy(proxy: "StateProxy") -> None:
    """Reset StateProxy to a clean state for testing.

    Performs a full shutdown/initialize cycle so that the proxy and its children
    (Bus, Scheduler) go through proper lifecycle transitions.  The shutdown
    clears the states cache, removes bus listeners, and cancels scheduler jobs.
    The subsequent initialize re-subscribes to events and reloads the cache
    (which will be empty when backed by an AsyncMock API).

    This allows module-scoped fixtures to be reused across tests without
    state pollution.

    Args:
        proxy: The StateProxy instance to reset

    Raises:
        TimeoutError: If the websocket is connected and the initial state capability never arrives.
    """
    await proxy.shutdown()
    await proxy.initialize()
    generation = proxy.hassette.websocket_service.get_connected_generation()
    if generation is not None:
        ready = await proxy.wait_initial_state_capability(timeout=WAIT_FOR_READY_TIMEOUT_SECONDS)
        if not ready:
            raise TimeoutError("Timed out waiting for StateProxy initial state capability during reset")


def reset_integration(service: "HarnessIntegrationService") -> None:
    """Forget every committed entity, supplied restored state and owner, and zero the entity revision.

    A harness's in-memory integration service keeps what one test committed until this runs, so the next
    test on a shared harness would otherwise see its entities. ``boot_id`` stays: it identifies the service
    instance, which survives the reset.

    Args:
        service: The harness's integration service.
    """
    service._entities.clear()
    service._supplied.clear()
    service._owners.clear()
    service.entity_revision = 0


async def reset_app_handler(app_handler: "AppHandler", original_manifests: dict[str, "AppManifest"]) -> None:
    """Reset AppHandler to a clean state by re-bootstrapping from a manifest snapshot.

    Performs a full bootstrap cycle: stop all running apps, clear registry state,
    restore manifests from a deep copy, and re-bootstrap. This mirrors the
    framework startup path.

    Args:
        app_handler: The AppHandler instance to reset.
        original_manifests: The post-bootstrap manifest snapshot to restore from.
    """
    for app_key in app_handler.registry.app_keys():
        await app_handler.stop_app(app_key)

    # Clear test-owned listeners before re-bootstrap so they don't fire
    # on APP_LOAD_COMPLETED events during bootstrap_apps().
    app_handler.hassette.bus_service.remove_listeners_by_owner("test")

    app_handler.registry.clear_all()
    app_handler.registry.set_manifests({k: v.model_copy(deep=True) for k, v in original_manifests.items()})
    await app_handler.bootstrap_apps(admission_mode=AppAdmissionMode.WAIT_FOR_RELEASE)


def reset_error_handlers(bus: "Bus", scheduler: "Scheduler") -> None:
    """Clear the app-level error handlers a test set through ``on_error()`` on ``bus`` and ``scheduler``."""
    bus._error_handler = None
    scheduler._error_handler = None
