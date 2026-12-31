"""Telling whether code runs inside an app's lifecycle hook that a pass is waiting for."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from hassette.context import CURRENT_EXECUTION, use
from hassette.core.execution_context import ExecutionMarker

HOOK_RUN: "ContextVar[HookRun | None]" = ContextVar("HOOK_RUN", default=None)
"""The hook run the current code belongs to. Tasks and sync-hook threads a hook starts inherit it with its context.

``CommandExecutor.execute`` clears it, because a pass doesn't wait for an event handler or a job. A hook that itself
waits for one that asks for an action is held until the startup or shutdown timeout."""


@dataclass
class HookRun:
    """One app instance's lifecycle hooks while a pass waits for them."""

    instance_name: str
    active: bool = True


@contextmanager
def running_hooks(app_key: str, instance_name: str) -> Iterator[None]:
    """Mark everything started inside as the hooks of ``app_key``'s ``instance_name``, until the block ends.

    What a hook leaves running keeps its context, so the mark is switched off as well as reset. Blocking calls
    are credited to that app, its leftover tasks' included, even when another app's handler asked for this start or
    stop.
    """
    run = HookRun(instance_name)
    token = HOOK_RUN.set(run)
    try:
        with use(CURRENT_EXECUTION, ExecutionMarker(app_key, instance_name)):
            yield
    finally:
        run.active = False
        HOOK_RUN.reset(token)


def active_hook() -> str | None:
    """The instance whose still-running lifecycle hook the caller belongs to, or ``None`` outside one."""
    run = HOOK_RUN.get()
    return run.instance_name if run is not None and run.active else None
