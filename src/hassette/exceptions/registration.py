"""Errors from registering listeners and jobs and from dependency injection."""

from typing import Any

from hassette.exceptions.base import HassetteError

MAX_ISSUES_IN_SUMMARY = 5


class DependencyError(HassetteError):
    """Base class for dependency-related errors."""


class DependencyInjectionError(DependencyError):
    """Raised when a handler or predicate signature or its annotations can't be used.

    The signature checks apply to every bus handler and scheduler ``where=`` predicate,
    whether or not it uses ``D.*`` annotations. This exception indicates a user error
    in the callable's definition, such as:
    - Using invalid parameter types (*args, positional-only)
    - Missing required type annotations
    - Incompatible annotation types

    These errors should be fixed by updating the handler signature.
    """

    suggestion = (
        "See the supported handler signatures at "
        "https://hassette.readthedocs.io/en/stable/pages/core-concepts/bus/dependency-injection/"
    )


class DependencyResolutionError(DependencyError):
    """Raised when dependency injection fails during runtime extraction or conversion.

    This exception indicates a runtime issue with:
    - Extracting parameter values from events
    - Converting values to expected types
    - Type mismatches between extracted values and annotations

    These errors may indicate issues with event data, converter logic, or type registry.
    """


class ListenerNameRequiredError(HassetteError):
    """Raised when a DB-registered listener is given an empty ``name``.

    Leaving ``name=`` out of a registration call raises ``TypeError`` instead.

    Attributes:
        handler_method: Fully-qualified name of the handler function.
        topic: The event topic the listener was being registered for.
    """

    def __init__(self, handler_method: str, topic: str) -> None:
        self.handler_method = handler_method
        self.topic = topic
        super().__init__(
            "Listener registration requires a name.\n\n"
            f"  handler: {handler_method}\n"
            f"  topic:   {topic}\n\n"
            'Provide a stable name via the `name=` parameter on the registration call, e.g. name="my_listener".'
        )


class SchedulerNameRequiredError(HassetteError):
    """Raised when a scheduled job is given an empty ``name``.

    Leaving ``name=`` out of a registration call raises ``TypeError`` instead.

    Attributes:
        handler_method: Fully-qualified name of the handler function.
        trigger_description: Human-readable description of the trigger the job was being scheduled with.
    """

    def __init__(self, handler_method: str, trigger_description: str) -> None:
        self.handler_method = handler_method
        self.trigger_description = trigger_description
        super().__init__(
            "Scheduled job registration requires a name.\n\n"
            f"  handler: {handler_method}\n"
            f"  trigger: {trigger_description}\n\n"
            "Provide a stable name via the `name=` parameter:\n\n"
            '  self.scheduler.run_in(self.handler, 5, name="my_job")'
        )


class JobRemovedError(HassetteError):
    """Raised when submitting or otherwise acting on a scheduler job whose registration was removed.

    Raised by ``SchedulerService.submit_job()`` when a job's ``db_id`` no longer maps to
    the same live object in the service's registry — the registration was removed (via
    ``Job.remove()``, ``Scheduler.remove_job()``/``remove_group()``, owner shutdown, or
    ``if_exists="replace"``) after the caller obtained its handle. The HTTP layer translates
    this into a 409 response for remote submission of a non-live persisted job.
    """

    def __init__(self, job_name: str, db_id: int | None = None) -> None:
        self.job_name = job_name
        self.db_id = db_id
        super().__init__(f"Job {job_name!r} (db_id={db_id!r}) is no longer registered and cannot be submitted.")


class DuplicateListenerError(HassetteError):
    """Raised at call time when a second listener with the same ``(name, topic)`` is registered.

    Applies within the same app instance in the same session.

    Detected in-memory by the Bus before any database write. Cross-session duplicates
    are handled by upsert and are not an error.

    Attributes:
        name: The stable name that collided.
        topic: The event topic both listeners were registered for.
        existing_handler: Fully-qualified name of the already-registered handler.
        duplicate_handler: Fully-qualified name of the handler that triggered the error.
    """

    def __init__(self, name: str, topic: str, existing_handler: str, duplicate_handler: str) -> None:
        self.name = name
        self.topic = topic
        self.existing_handler = existing_handler
        self.duplicate_handler = duplicate_handler
        super().__init__(
            f"A listener named {name!r} is already registered for topic {topic!r}.\n\n"
            f"  existing handler: {existing_handler}\n"
            f"  duplicate handler: {duplicate_handler}\n\n"
            "Use a different name for the second listener, or remove the first registration before re-registering."
        )


class RegistryValidationError(HassetteError):
    """Raised when startup registry validation finds error-level issues.

    Raised only by ``validate_registries(strict=True)`` after collecting all issues.
    ``Hassette(...)`` calls it without ``strict`` when it builds its tree, so a running instance
    logs registry issues as warnings and never raises this exception.

    Attributes:
        issues: The full list of validation issues found. Always contains at least
            one error-severity issue when this exception is raised.
    """

    def __init__(self, issues: list[Any]) -> None:
        self.issues = issues
        error_count = sum(1 for i in issues if i.severity == "error")
        warning_count = sum(1 for i in issues if i.severity == "warning")
        total = len(issues)
        summary_lines = [f"Registry validation failed: {error_count} error(s), {warning_count} warning(s)"]
        summary_lines.extend(
            f"  [{i.severity.upper()}] {i.registry}: {i.message}" for i in issues[:MAX_ISSUES_IN_SUMMARY]
        )
        if total > MAX_ISSUES_IN_SUMMARY:
            summary_lines.append(f"  ... and {total - MAX_ISSUES_IN_SUMMARY} more issue(s)")
        super().__init__("\n".join(summary_lines))
