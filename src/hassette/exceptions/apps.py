"""Errors from app and resource lifecycle: startup gating, readiness, restarts and removal."""

from typing import TYPE_CHECKING, Literal

from hassette.exceptions.base import FatalError, HassetteError

if TYPE_CHECKING:
    from hassette.resources.shutdown_outcome import ShutdownOutcome
    from hassette.schemas.app_outcomes import InstanceOutcome


class SchedulerStoppedError(RuntimeError, HassetteError):
    """Raised when a job is submitted (``Job.submit()``) after its app started stopping, or its scheduler stopped.

    A rejected submission never looks accepted. The job's registration may still be live: the scheduler is what can
    no longer run work. An app's own shutdown hooks count as stopping, so an ``on_shutdown`` that needs the job's
    work runs the method itself: it awaits an ``async`` method, or ``self.task_bucket.run_in_thread(method)`` for a
    sync one. An ``AppSync`` app's ``on_shutdown_sync`` calls a sync method directly.
    """


class AppBootstrapNotReleasedError(HassetteError):
    """Raised when an app start/reload is requested before bootstrap release opens."""


class AppBlockedError(HassetteError):
    """Raised when a manual start/reload is requested for an app the exclusive-app filter has blocked.

    The filter is set by ``--app``, and beats every start or reload made by hand. ``outcomes`` holds what was
    stopped before the request was rejected; empty when nothing ran.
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


class AppActionFromHookError(HassetteError):
    """Raised when an app's lifecycle hook asks Hassette to start, stop or reload an app.

    Hassette runs one round of starts and stops at a time, and each round waits for the hooks it runs. A hook that
    waits for another round would wait for itself, so the call is rejected at once. It covers ``on_initialize``,
    ``on_shutdown``, and any task the hook started, until Hassette stops waiting for the hook. Make the call from
    an event handler or a scheduled job instead.
    """


class ReloadConfigInvalidError(HassetteError):
    """Raised when the configuration can't be read again because it is invalid on disk. No app was reloaded.

    ``reload_all()`` and ``reload_changed()`` pass it to their caller. After a file change it is only logged.

    The message leaves out pydantic's copy of the rejected input, which can be a secret, since callers show it to users.
    A validator on a secret setting must not repeat the value in its own message.
    """


class AppActionsClosedError(HassetteError):
    """Raised when an app start, stop or reload can't run because Hassette is shutting down."""


class ResourceFailedError(HassetteError):
    """A resource's lifecycle operation failed, and that failure has already been reported.

    Raised by the lifecycle front doors when their operation fails: ``await resource.initialize()``,
    ``await resource.shutdown()`` (when its coordinator fails; failed hooks are returned in the outcome), the task
    ``start()`` returns, and ``start()``'s own refusal. A re-entrant call raises ``LifecycleReentryError`` instead.

    The failure was logged with its traceback and handed to the failure sink before this was raised, so a site
    that receives one doesn't report it as a new failure: the failure channel logs one WARNING naming the
    resource instead. The framework raises this type; user code that raises it itself gets the same one-line
    WARNING, with no traceback.

    A failure can pass through several resources (a hook awaits another resource's ``initialize()``). Each hop
    raises a new ``ResourceFailedError`` for the exception it received. The constructor chains to that exception
    (``__cause__``), so the traceback shows every hop, while ``original`` always names the root exception.

    Attributes:
        resource_name: The ``unique_name`` of the resource whose operation failed.
        operation: ``"initialize"`` or ``"shutdown"``.
        original: The root exception: what the failing hook or step raised, or the ``RestartRefusedError``
            when a front door refused a new attempt.
    """

    resource_name: str
    operation: Literal["initialize", "shutdown"]
    original: BaseException

    def __init__(
        self,
        resource_name: str,
        operation: Literal["initialize", "shutdown"],
        cause: BaseException,
        *,
        detail: str | None = None,
    ) -> None:
        """Wrap ``cause``, the already-reported exception this hop received.

        Args:
            resource_name: The ``unique_name`` of the resource whose operation failed.
            operation: ``"initialize"`` or ``"shutdown"``.
            cause: The exception being converted, set as ``__cause__``. ``original`` is its root: ``cause``
                itself, or ``cause.original`` when ``cause`` is a ``ResourceFailedError``.
            detail: Extra text appended to the message, such as other failed children.
        """
        # Set here rather than with `raise ... from` at each call site: some callers return the wrapper for a
        # front door to raise. Setting __cause__ also sets __suppress_context__.
        self.__cause__ = cause
        original = cause.original if isinstance(cause, ResourceFailedError) else cause
        self.resource_name = resource_name
        self.operation = operation
        self.original = original
        # Not safe_str(): hassette.exceptions imports nothing from hassette.utils, whose package imports it.
        try:
            text = str(original)
        except Exception:
            text = "<str() failed>"
        described = f"{type(original).__name__}: {text}" if text else type(original).__name__
        message = f"{resource_name} failed to {operation}: {described}"
        super().__init__(f"{message}; {detail}" if detail else message)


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
    """Raised when a resource's own code calls one of its lifecycle methods.

    The methods are ``initialize()``, ``start()``, and ``shutdown()``. The resource's own code is its lifecycle
    hooks, and any handler, job, or task that belongs to it or to one of its children. For an app, that is
    everything run through ``self.bus``, ``self.scheduler``, and ``self.task_bucket``.

    A resource can't drive its own lifecycle. ``shutdown()`` cancels the resource's handlers, jobs, and tasks, so
    it would cancel its own caller partway through, and a hook runs on the task the call would have to wait for.
    All three methods follow the one rule, including where ``initialize()`` or ``start()`` would have had nothing
    to do. The error is raised before the call starts, stops, or cancels anything. If a hook lets it escape, that
    hook fails, as with any other exception.

    To make an app stop reacting to events, call ``cancel()`` on its subscriptions and ``remove()`` on its jobs. A
    hook that can't continue should raise or return.

    A hook is only stopped from calling its own resource's lifecycle methods. A child's hook that calls its
    parent's, or two resources' hooks that wait on each other, are not detected: they hang until a timeout or the
    owner's shutdown deadline ends the wait.

    Attributes:
        resource_name: The ``unique_name`` of the resource whose lifecycle was re-entered.
        method_name: The name of the lifecycle method that was called.
    """

    def __init__(self, resource_name: str, method_name: str) -> None:
        self.resource_name = resource_name
        self.method_name = method_name
        super().__init__(
            f"'{resource_name}' called its own {method_name}() from one of its hooks, handlers, jobs or tasks. "
            "The call was rejected before it changed anything: a resource can't start or stop itself from its own "
            "code. To make an app stop reacting to events, call cancel() on its subscriptions and remove() on its "
            "jobs. To stop the app, use the web UI or `hassette app stop`. A hook that can't continue should raise "
            "or return."
        )
