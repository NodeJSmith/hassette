"""Reset a not-yet-started shutdown request on a Hassette or resource tree."""

from typing import TYPE_CHECKING

from hassette_wire import ResourceStatus

from hassette.resources.lifecycle import mark_ready
from hassette.types.enums import ACTIVE_STATUSES

if TYPE_CHECKING:
    from hassette.core.core import Hassette
    from hassette.resources.base import Resource


def _reject_if_active_or_reported(resource: "Resource") -> None:
    """Raise if ``resource`` has an active shutdown task or any stored shutdown outcome.

    Reset is limited to a shutdown request that has never started a teardown attempt — an
    active shutdown task (in progress) or a completed one (a stored outcome, restart-safe or
    not) both mean a real teardown attempt happened, and this helper must never clear
    that evidence or fabricate a fresh lifecycle state on top of it. In particular, no
    test-only reset may clear an outcome whose ``is_restart_safe`` is ``False`` — it has no
    in-process reset path, by design.
    """
    if resource._shutdown_task is not None or resource._shutdown_outcome is not None:
        raise RuntimeError(
            f"reset_hassette_lifecycle() cannot reset '{resource.unique_name}': it has an active "
            "shutdown task or a stored shutdown outcome. Reset is limited to a shutdown request "
            "that has not yet started a teardown attempt; construct a fresh instance instead."
        )


def _reject_tree_if_active_or_reported(resource: "Resource") -> None:
    """Validate ``resource`` and every current descendant before any shutdown/ready state is mutated.

    ``reset_hassette_lifecycle()`` calls this on the whole tree after restoring ``children`` to
    an ``original_children`` snapshot (if given) but before clearing ``shutdown_event`` or any
    other state. The whole tree is validated before any resource is mutated, so a failing
    descendant cannot leave the tree half-reset. Validating the restored tree means test-added
    children that ``original_children`` discards never block a reset.
    """
    _reject_if_active_or_reported(resource)
    for child in resource.children:
        _reject_tree_if_active_or_reported(child)


def reset_resource_flags(resource: "Resource") -> None:
    """Recursively reset a not-yet-started shutdown request on all descendants of a resource.

    The resource itself is not reset.

    Does not validate: the caller must run ``_reject_tree_if_active_or_reported()`` on the whole
    tree first, so a failing descendant cannot leave the tree half-reset. Never clears coordinator fields
    (``_shutdown_task``, ``_shutdown_body_task``, ``_shutdown_outcome``); those are not
    test-resettable.
    """
    for child in resource.children:
        child.shutdown_event.clear()
        reset_resource_flags(child)


async def reset_hassette_lifecycle(hassette: "Hassette", *, original_children: list["Resource"] | None = None) -> None:
    """Clear Hassette's not-yet-started shutdown request for module-scoped fixture reuse.

    This helper is intentionally limited: it only clears an in-flight shutdown *request*
    (``shutdown_event``) that has not yet started a teardown attempt, and marks the instance as
    ready again, optionally restoring the ``children`` list to a previously captured snapshot.
    It does **not** undo the effects of a full ``await hassette.shutdown()`` call (such as
    closed event streams, a stored shutdown outcome, or fully shut-down children) and must not
    be used to revive a Hassette that has been completely shut down.

    Args:
        hassette: The Hassette instance whose shutdown/ready flags should be
            cleared for test-fixture reuse.
        original_children: If provided, restore the children list to this snapshot before
            validating the tree -- so a test that dynamically added its own children (e.g.
            dummy services) can still reset even if those now-discarded children have an
            active shutdown task or a stored shutdown outcome.

    Raises:
        RuntimeError: If event streams were already closed by a full shutdown, or if the root
            or any descendant has an active shutdown task or a stored shutdown outcome.
    """
    if hassette.event_streams_closed:
        msg = (
            "reset_hassette_lifecycle() cannot be used after a full Hassette "
            "shutdown (event streams are already closed). Create a fresh Hassette "
            "instance instead."
        )
        raise RuntimeError(msg)

    # Restore the children snapshot (if given) *before* validating the tree, not after -- a
    # test that dynamically added its own children (e.g. dummy services registered directly
    # under `hassette`) is exactly what this snapshot exists to discard. Those children are
    # about to be dropped from the tree entirely, so their own shutdown/outcome state is
    # irrelevant to whether reset can proceed; validating before the restore would reject a
    # reset the caller can perfectly well do, over state that is about to become unreachable
    # anyway.
    if original_children is not None:
        hassette.children[:] = original_children

    _reject_tree_if_active_or_reported(hassette)

    hassette.shutdown_event.clear()
    hassette._fatal_shutdown_reason = None
    mark_ready(hassette, reason="reset for test")

    # Reset _status to RUNNING via the ._status bypass so that subsequent calls to
    # hassette.shutdown() in the next test see RUNNING → STOPPING, which is a valid
    # transition.  Without this reset, a previous test's hassette.shutdown() would
    # leave status=STOPPED; the next test's shutdown() would attempt STOPPED → STOPPING,
    # which is invalid under strict lifecycle mode.
    if hassette._status not in ACTIVE_STATUSES:
        hassette._status = ResourceStatus.RUNNING

    reset_resource_flags(hassette)
