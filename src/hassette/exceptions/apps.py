"""Errors from app and resource lifecycle: startup gating, readiness, restarts and removal."""

from typing import TYPE_CHECKING

from hassette.exceptions.base import FatalError, HassetteError

if TYPE_CHECKING:
    from hassette.resources.shutdown_outcome import ShutdownOutcome
    from hassette.schemas.app_outcomes import InstanceOutcome


class ResourceNotReadyError(HassetteError):
    """Raised when the state cache is read before it is available, such as before the first sync with Home Assistant."""


class TaskBucketSealedError(RuntimeError, HassetteError):
    """Raised when a sealed ``TaskBucket`` rejects new work.

    Subclasses ``RuntimeError`` so callers that only care that spawning failed keep working. The distinct type exists so
    a call site willing to accept *this* specific rejection can catch it without also swallowing unrelated ``spawn()``
    failures — the reason the sync removal paths catch it rather than pre-checking ``TaskBucket.is_sealed``.

    A pre-check cannot be correct for a cross-thread caller: ``spawn()`` hands the work to the loop thread via
    ``call_soon_threadsafe`` and re-checks the seal there, so a caller on a worker thread can read ``is_sealed`` as
    ``False`` and still be rejected when the loop thread seals the bucket before the queued callback runs. Catching at
    the spawn boundary makes the admission decision atomic with the spawn itself.
    """


class WriteQueueUnavailableError(RuntimeError, HassetteError):
    """Raised by ``DatabaseService.submit()``/``enqueue()`` when the write queue is gone.

    Subclasses ``RuntimeError`` so existing callers that only care "submission failed" keep working. The distinct type
    exists so ``update_heartbeat()`` can count exactly this rejection as a heartbeat failure without also swallowing an
    unrelated ``RuntimeError`` raised from inside the submitted coroutine (e.g. ``Hassette.session_id`` racing a session
    teardown) under the same except clause.
    """


class AppBootstrapNotReleasedError(HassetteError):
    """Raised when an app start/reload is requested before bootstrap release opens."""


class AppBlockedError(HassetteError):
    """Raised when a manual start/reload is requested for an app the exclusive-app filter has blocked.

    The filter is set by ``--app``. Without this, the caller would get a success for a request the
    registry silently no-ops — see AppLifecycleService's blocked-app guards. ``outcomes`` holds what a
    reload's stop half did before the start was refused; empty when nothing ran.
    """

    def __init__(self, msg: str, *, outcomes: "tuple[InstanceOutcome, ...]" = ()) -> None:
        super().__init__(msg)
        self.outcomes = outcomes


class AppRemovedError(HassetteError):
    """Raised when a start or reload finds its app's manifest gone, such as after a config change mid-request.

    ``outcomes`` holds what a reload's stop half did before the manifest was found missing; empty when nothing ran.
    """

    def __init__(self, msg: str, *, outcomes: "tuple[InstanceOutcome, ...]" = ()) -> None:
        super().__init__(msg)
        self.outcomes = outcomes


class AppPrecheckFailedError(HassetteError):
    """Raised at startup when at least one app failed to load; the earlier log lines name each app and its error."""


class RestartRefusedError(FatalError):
    """Raised when a lifecycle front door refuses a new attempt because work from the last teardown may still run.

    Carries the resource identity and the exact stored ``ShutdownOutcome`` (``is_restart_safe`` is always
    ``False`` whenever this exception is raised: a task was still running, or the result is ``INCOMPLETE``)
    so a caller can inspect why restart was refused without re-deriving it from logs. The message gives the
    result, the reason and the names still running, so existing exception logging remains useful on its
    own. Inherits ``FatalError`` because a restart-unsafe object can never recover safely in-process; only
    process replacement can, and that is the embedding host or supervisor's responsibility.

    Attributes:
        resource_name: The ``unique_name`` of the resource that refused to restart.
        outcome: The stored ``ShutdownOutcome``.
    """

    def __init__(self, resource_name: str, outcome: "ShutdownOutcome") -> None:
        self.resource_name = resource_name
        self.outcome = outcome

        msg = f"Restart refused for '{resource_name}': teardown was not proven restart-safe ({outcome.result.name})."
        if outcome.reason:
            msg += f" {outcome.reason}."
        if outcome.still_running:
            msg += f" Still running: {', '.join(outcome.still_running)}."

        super().__init__(msg)


class LifecycleReentryError(HassetteError):
    """Raised when a lifecycle front door is invoked from the resource's own active lifecycle code.

    The front doors are ``initialize()``, ``start()``, and ``shutdown()``; the
    guarded callers are the resource's own active initialization coordinator, shutdown
    coordinator, or shutdown body.

    A hook that calls back into its own owner's lifecycle orchestration cannot be joined,
    cancelled, or awaited safely -- the calling task *is* the coordinator or body being awaited,
    so joining or cancelling it would create a self-referential deadlock or cancellation cycle.
    Raised before creating, joining, or cancelling another lifecycle task. A hook that cannot
    continue should raise or return and let its lifecycle owner decide recovery.

    Detection is limited to a resource re-entering its own active coordinator or body task.
    Cross-resource lifecycle cycles -- a child's hook calling into its parent's lifecycle, or two
    resources awaiting each other -- are not detected here and rely on the whole-body shutdown
    timeout to eventually force-terminate.

    Attributes:
        resource_name: The ``unique_name`` of the resource whose lifecycle was re-entered.
        method_name: The name of the front-door method that detected the re-entrant call.
    """

    def __init__(self, resource_name: str, method_name: str) -> None:
        self.resource_name = resource_name
        self.method_name = method_name
        super().__init__(
            f"Lifecycle re-entry detected for '{resource_name}': '{method_name}' was called from "
            "its own active initialization coordinator, shutdown coordinator, or shutdown body. "
            "Hooks must not call back into lifecycle orchestration; raise or return instead."
        )
