"""The process's current ``Hassette`` root and the per-task context values.

The current root is one plain module-level slot, not a ``ContextVar``: one live root runs per process, and a plain
slot reads the same from every Task, thread and ``contextvars.Context`` (uvicorn's request contexts, a finalizer
driving a harness's stop). ``use_hassette()`` is the only writer. ``create_core()`` and the test harness enter it
around building their root; the current root is the most recently entered one still active, so a nested harness
hands the outer root back on exit, and roots that exit out of order still leave the right one current.
"""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, TypeVar

from hassette.exceptions import HassetteNotInitializedError, RootNotCurrentError

if TYPE_CHECKING:
    from hassette import Hassette, TaskBucket
    from hassette.core.execution_context import ExecutionMarker

CURRENT_BUCKET: ContextVar["TaskBucket | None"] = ContextVar("CURRENT_BUCKET", default=None)
CURRENT_EXECUTION_ID: ContextVar[str | None] = ContextVar("CURRENT_EXECUTION_ID", default=None)
"""UUIDv7 set for the duration of each handler/job execution. Spawned sub-tasks inherit a snapshot
of this value at creation time; the snapshot is NOT cleared when the originating execution ends."""

CURRENT_EXECUTION: ContextVar["ExecutionMarker | None"] = ContextVar("CURRENT_EXECUTION", default=None)
"""Whose code is running: the handler or job execution, or the app lifecycle hook, that blocking calls are credited to.

Inherited like ``CURRENT_EXECUTION_ID``, so a task an app starts keeps naming that app after the execution or hook
ends. The two differ inside a hook: ``running_hooks()`` replaces this with the hook's own app, while the ID, if a
handler asked for the start or stop, stays that handler's so its log lines correlate."""

T = TypeVar("T")
RootT = TypeVar("RootT", bound="Hassette")

_active_roots: "list[Hassette]" = []
"""Every root inside a ``use_hassette()`` block, oldest first; the last is the current root."""


def get_hassette() -> "Hassette":
    """Return the current ``Hassette`` root.

    Raises:
        HassetteNotInitializedError: If no root is current.
    """
    if not _active_roots:
        raise HassetteNotInitializedError("No Hassette instance is current; build one with create_core().")
    return _active_roots[-1]


def try_get_hassette() -> "Hassette | None":
    """Return the current ``Hassette`` root, or ``None`` when no root is current."""
    return _active_roots[-1] if _active_roots else None


@contextmanager
def use_hassette(build: Callable[[], RootT]) -> Generator[RootT, Any, Any]:
    """Run ``build``, make its result the current root for the block, and drop it from the active roots on exit.

    ``build`` runs while the previous root is still current, so it should read no global. On exit, from whichever
    Task, thread or context it runs in, the most recently entered root still active becomes current again. That
    holds when overlapping roots (concurrent test harnesses) exit out of order, though while they overlap every one
    of them reads the newest as current: one live root per process.
    """
    root = build()
    _active_roots.append(root)
    try:
        yield root
    finally:
        _active_roots.remove(root)


def require_current(root: "Hassette") -> None:
    """Raise ``RootNotCurrentError`` unless ``root`` is the current root, naming which cause it hit.

    Raises:
        RootNotCurrentError: If no root is current, or another root is.
    """
    current = try_get_hassette()
    if current is root:
        return
    if current is None:
        raise RootNotCurrentError(
            "This Hassette is not the current root: no root is current. "
            "Build and run it through create_core(), which makes it current."
        )
    raise RootNotCurrentError(
        "This Hassette is not the current root: another Hassette is current. "
        "Only one live Hassette runs per process; stop the other before running this one."
    )


@contextmanager
def use(var: ContextVar[T], value: T) -> Generator[None, Any, Any]:
    """Temporarily set a ContextVar to `value` within a block."""
    token = var.set(value)
    try:
        yield
    finally:
        var.reset(token)


@contextmanager
def use_task_bucket(bucket: "TaskBucket") -> Generator[None, Any, Any]:
    """Temporarily set the current TaskBucket within a block."""
    with use(CURRENT_BUCKET, bucket):
        yield
