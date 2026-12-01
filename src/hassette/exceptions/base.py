"""Base classes, warnings, and configuration errors shared by every Hassette exception module."""

from hassette.exception_base import ReconstructibleError


class HassetteForgottenAwaitWarning(RuntimeWarning):
    """Warning emitted when a protected registration/scheduling method is called without ``await``.

    Fired from ``RegistrationHandle.__del__`` when the handle is garbage-collected without ever being
    awaited, sent to, thrown into, or closed. The message names the owning app and the call site.

    Integrates with ``-W error``/``pytest.warns``/``filterwarnings`` like any ``RuntimeWarning``.
    """


class HassetteBlockingIOWarning(RuntimeWarning):
    """Warning emitted when a blocking call is detected on the shared event loop.

    Fired by Tier 1 (responsiveness watchdog) when loop lag exceeds the configured threshold, whether
    blocking I/O or CPU-bound work held the loop. Also fired by Tier 2 (call-site interception) when a
    blocking I/O primitive is called on the loop thread.
    The message names the offending app, handler/job, and (where available) the source line.

    Integrates with ``-W error``/``pytest.warns``/``filterwarnings`` like any ``RuntimeWarning``.
    """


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
    """Custom exception to indicate a fatal error in the application.

    A service whose ``serve()`` raises one ends CRASHED instead of FAILED; whether that ends the
    process follows the service's ``required`` declaration, like any other serve failure.
    """


class ServeEndedError(HassetteError):
    """A required service's ``serve()`` returned, or its serve task was cancelled, without a shutdown request.

    Reported as that service's failure, so a required service can't stop silently.
    """


class BaseUrlRequiredError(FatalError):
    """Custom exception to indicate that the base_url configuration is required."""

    suggestion = "Set `base_url` in your configuration file to a full URL, e.g. 'http://homeassistant.local:8123'."


class IPV6NotSupportedError(FatalError):
    """Custom exception to indicate that IPv6 addresses are not supported in base_url."""

    suggestion = "Use the IPv4 address or hostname of your Home Assistant instance instead."


class SchemeRequiredInBaseUrlError(FatalError):
    """Custom exception to indicate that the base_url must include a scheme (http:// or https://)."""

    suggestion = "Prefix `base_url` with 'http://' or 'https://'."


class InvalidInheritanceError(TypeError, HassetteError):
    """Raised when a class inherits from App incorrectly."""


class UndefinedUserConfigError(TypeError, HassetteError):
    """Raised when a class does not define a user_config_class."""


class ConfigError(ValueError, HassetteError):
    """The configuration is invalid as written and must be edited; ``hassette run`` exits 78 on it."""


class CannotOverrideFinalError(TypeError, HassetteError):
    """Custom exception to indicate that a final method or class cannot be overridden."""

    def __init__(
        self,
        method_name: str,
        origin_name: str,
        subclass_name: str,
        suggested_alt: str | None = None,
        location: str | None = None,
    ):
        msg = (
            f"App '{subclass_name}' attempted to override the final lifecycle method "
            f"'{method_name}' defined in {origin_name!r}."
        )
        if location:
            msg += f" (at {location})"
        super().__init__(msg)
        if suggested_alt:
            self.suggestion = f"Use '{suggested_alt}' instead."


class HassetteNotInitializedError(RuntimeError, HassetteError):
    """Exception raised when Hassette is not initialized in the current context."""


class UnableToConvertValueError(HassetteError):
    """Raised when a raw value cannot be converted from one type to another via the TypeRegistry."""
