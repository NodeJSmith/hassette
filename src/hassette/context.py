"""The process's current ``Hassette`` root and the per-task context values.

The current root is one plain module-level slot, not a ``ContextVar``: one live root runs per process, and a plain
slot reads the same from every Task, thread and ``contextvars.Context`` (uvicorn's request contexts, a finalizer
driving a harness's stop). ``use_hassette()`` is the only writer. ``create_core()`` and the test harness enter it
around building their root and restore the previous root on exit, so a nested harness hands the outer root back.
"""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, TypeVar

from hassette.exceptions import HassetteNotInitializedError, RootNotCurrentError

if TYPE_CHECKING:
    from hassette import Hassette, TaskBucket

CURRENT_BUCKET: ContextVar["TaskBucket | None"] = ContextVar("CURRENT_BUCKET", default=None)
CURRENT_EXECUTION_ID: ContextVar[str | None] = ContextVar("CURRENT_EXECUTION_ID", default=None)
"""UUIDv7 set for the duration of each handler/job execution. Spawned sub-tasks inherit a snapshot
of this value at creation time; the snapshot is NOT cleared when the originating execution ends."""

T = TypeVar("T")
RootT = TypeVar("RootT", bound="Hassette")

_current_root: "Hassette | None" = None


def get_hassette() -> "Hassette":
    """Return the current ``Hassette`` root.

    Raises:
        HassetteNotInitializedError: If no root is current.
    """
    if _current_root is None:
        raise HassetteNotInitializedError("No Hassette instance is current; build one with create_core().")
    return _current_root


def try_get_hassette() -> "Hassette | None":
    """Return the current ``Hassette`` root, or ``None`` when no root is current."""
    return _current_root


@contextmanager
def use_hassette(build: Callable[[], RootT]) -> Generator[RootT, Any, Any]:
    """Run ``build``, make its result the current root for the block, then restore the previous root.

    ``build`` runs while the previous root is still current, so it should read no global. The previous root is
    restored on exit, including when ``build`` raises, from whichever Task, thread or context the exit runs in.
    Roots that overlap and exit out of reverse order restore the wrong previous root; one live root per process
    rules that out.
    """
    global _current_root
    previous = _current_root
    try:
        root = build()
        _current_root = root
        yield root
    finally:
        _current_root = previous


def require_current(root: "Hassette") -> None:
    """Raise ``RootNotCurrentError`` unless ``root`` is the current root, naming which cause it hit.

    Raises:
        RootNotCurrentError: If no root is current, or another root is.
    """
    if _current_root is root:
        return
    if _current_root is None:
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
