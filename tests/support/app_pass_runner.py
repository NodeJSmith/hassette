"""Run app passes for an ``AppLifecycleService`` a test built itself, with no ``AppHandler`` serving it."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from hassette.core.app_lifecycle.service import AppLifecycleService
from hassette.utils.service_utils import cancel_and_drain


@asynccontextmanager
async def serving_passes(service: AppLifecycleService) -> AsyncIterator[AppLifecycleService]:
    """Serve ``service``'s start, stop and reload requests until the block ends, as if bootstrap had finished."""
    service._bootstrapped.set()
    passes = asyncio.create_task(service.run_passes())
    try:
        yield service
    finally:
        await cancel_and_drain(passes)
