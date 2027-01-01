"""Small asyncio helpers."""

import asyncio
from collections.abc import Coroutine
from typing import Any


async def finish_even_if_cancelled[T](work: Coroutine[Any, Any, T]) -> T:
    """Await ``work`` in its own task, so cancelling the caller doesn't stop it partway."""
    return await asyncio.shield(asyncio.create_task(work))
