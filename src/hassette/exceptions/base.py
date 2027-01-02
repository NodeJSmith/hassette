"""Base classes and warnings shared by every Hassette exception module, plus errors with no narrower home.

Those errors cover configuration, app class definitions, framework initialization and value conversion.
"""

from pathlib import Path

from hassette.exceptions._reconstructible import ReconstructibleError


class HassetteBlockingIOWarning(RuntimeWarning):
    """Warning emitted when a blocking call is detected on the shared event loop.

    Fired by Tier 1 (responsiveness watchdog) when loop lag exceeds the configured threshold, whether
    blocking I/O or CPU-bound work held the loop. Also fired by Tier 2 (call-site interception) when a
    blocking I/O primitive is called on the loop thread.
    The message names the offending app, handler/job, and (where available) the source line.

    Integrates with ``-W error``/``pytest.warns``/``filterwarnings`` like any ``RuntimeWarning``.

    ``str()`` gives ``summary`` followed by ``stack``, when there is one. Hassette stores the two apart: a log
    record's message holds ``summary``, and its ``stack`` holds ``stack``.
    """

    summary: str
    """The message without the stack."""

    stack: str | None
    """The blocked thread's stack as text, headed by a line saying what it is. ``None`` when none was captured."""

    def __init__(self, summary: str = "", stack: str | None = None) -> None:
        # Both go into ``args``: pytest-xdist and pickle rebuild a warning by calling its class with them.
        super().__init__(summary, stack)
        self.summary = summary
        self.stack = stack

    def __str__(self) -> str:
        return f"{self.summary}\n{self.stack}" if self.stack else self.summary


class HassetteError(ReconstructibleError):
    """Base exception for all Hassette errors.

    Set ``suggestion`` (as a class attribute or in ``__init__``) on user-facing errors to tell the user how to
    resolve them; ``__str__`` appends it on its own line. Internal errors leave it ``None`` and render unchanged.
    """

    suggestion: str | None = None

    def __str__(self) -> str:
        base = super().__str__()
        if self.suggestion:
            return f"{base}\n  Suggestion: {self.suggestion}"
        return base


class FatalError(HassetteError):
    """Raised when Hassette hits an error it can't recover from in-process.

    A service whose ``serve()`` raises one ends CRASHED instead of FAILED; whether that ends the
    process follows the service's ``required`` declaration, like any other serve failure.
    """


class ServeEndedError(HassetteError):
    """A required service's ``serve()`` returned, or its serve task was cancelled, without a shutdown request.

    Reported as that service's failure, so a required service can't stop silently.
    """


class BaseUrlRequiredError(FatalError):
    """Raised when ``base_url`` is missing from the configuration or has no hostname."""

    suggestion = "Set `base_url` in your configuration file to a full URL, e.g. 'http://homeassistant.local:8123'."


class IPV6NotSupportedError(FatalError):
    """Raised when ``base_url`` uses an IPv6 address, which Hassette doesn't support."""

    suggestion = "Use the IPv4 address or hostname of your Home Assistant instance instead."


class SchemeRequiredInBaseUrlError(FatalError):
    """Raised when ``base_url``'s scheme is missing, or is not ``http://`` or ``https://``."""

    suggestion = "Prefix `base_url` with 'http://' or 'https://'."


class InvalidInheritanceError(TypeError, HassetteError):
    """Raised when a class inherits from App incorrectly."""


class UndefinedUserConfigError(TypeError, HassetteError):
    """Raised when a class does not define a user_config_class."""


class ConfigError(ValueError, HassetteError):
    """The configuration is invalid as written and must be edited.

    ``hassette run`` exits with ``EX_CONFIG`` (``hassette.server``) on it.
    """

    path: Path | None = None
    """The config file the mistake is in, when the error could tell."""


class InvalidAppConfigError(ConfigError):
    """One app's ``[hassette.apps.<key>]`` entry fails validation."""

    def __init__(self, app_key: str, problem: object) -> None:
        super().__init__(f"Invalid app {app_key!r}: {problem}")
        self.app_key = app_key


class CannotOverrideFinalError(TypeError, HassetteError):
    """Raised when a class is defined that overrides a lifecycle method its base marks as final."""

    def __init__(
        self,
        method_name: str,
        origin_name: str,
        subclass_name: str,
        alternative: str | None = None,
        location: str | None = None,
    ) -> None:
        msg = (
            f"Class '{subclass_name}' attempted to override the final lifecycle method "
            f"'{method_name}' defined in {origin_name!r}."
        )
        if location:
            msg += f" (at {location})"
        super().__init__(msg)
        if alternative:
            self.suggestion = f"Use '{alternative}' instead."


class HassetteNotInitializedError(RuntimeError, HassetteError):
    """Exception raised when Hassette is not initialized in the current context."""


class RootNotCurrentError(RuntimeError, HassetteError):
    """Raised by ``Hassette.run_forever()`` when the root it runs is not the current one.

    The current root is the one ``create_core()`` (or the test harness) put in the instance slot. A root run
    outside them would parse timestamps in the system timezone and read default config, so it refuses to run.
    """


class UnableToConvertValueError(HassetteError):
    """Raised when a raw value cannot be converted from one type to another via the TypeRegistry."""
