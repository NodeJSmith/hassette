from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict

from hassette_wire.apps import InstanceOutcome
from hassette_wire.lenient import LenientValue, UnknownValue


class ProblemCode(StrEnum):
    """Machine-readable reason carried in the ``code`` member of every web API error body.

    Each code maps to exactly one HTTP status, except ``http_error``, which carries whatever
    status the underlying error had. Before 1.0, renaming or removing a code, or changing its
    status, is a breaking change and is flagged as one; adding a code is not.
    """

    INVALID_APP_KEY = "invalid_app_key"
    """400: the app key in the path is not a syntactically valid app key."""

    APP_NOT_FOUND = "app_not_found"
    """404: no app with this key is configured."""

    INSTANCE_NOT_FOUND = "instance_not_found"
    """404: the app's current config has no instance with this name."""

    BOOTSTRAP_NOT_RELEASED = "bootstrap_not_released"
    """409: app bootstrap prerequisites are not ready yet. Retry later."""

    APP_BLOCKED = "app_blocked"
    """409: the app is excluded by the ``--app`` filter. Retrying won't help."""

    RELOAD_CONFIG_INVALID = "reload_config_invalid"
    """409: a reload of all or changed apps found the configuration on disk invalid, so no app was reloaded. Retry
    once it is fixed."""

    NEEDS_RESTART = "needs_restart"
    """409: an instance the start, stop, or reload targeted needs a hassette restart, so nothing was done to it.
    Retrying won't help until hassette restarts."""

    ACTION_FAILED = "action_failed"
    """500: the start, stop, or reload failed on at least one instance it targeted."""

    DATABASE_UNAVAILABLE = "database_unavailable"
    """503: the database could not be read."""

    HOME_ASSISTANT_UNAVAILABLE = "home_assistant_unavailable"
    """503: the answer comes from Home Assistant, and it couldn't be read."""

    SOURCE_NOT_FOUND = "source_not_found"
    """404: the app's source file does not exist."""

    PATH_TRAVERSAL = "path_traversal"
    """403: the app's source path resolves outside its app directory."""

    SOURCE_UNAVAILABLE = "source_unavailable"
    """500: the app's source file exists but could not be read."""

    INVALID_CREDENTIALS = "invalid_credentials"
    """401: the username or password is wrong."""

    INVALID_SETUP_CODE = "invalid_setup_code"
    """401: the setup code isn't the one in the startup log."""

    SIGN_IN_PAUSED = "sign_in_paused"
    """429: too many wrong passwords. The ``Retry-After`` header says how many seconds until the next try."""

    ACCOUNT_EXISTS = "account_exists"
    """409: the server already has its account."""

    NO_ACCOUNT = "no_account"
    """409: the server has no account yet."""

    API_TOKEN_NOT_ALLOWED = "api_token_not_allowed"  # noqa: S105 - an error code, not a credential
    """403: an API token can't manage the account or other tokens."""

    API_TOKEN_NOT_FOUND = "api_token_not_found"  # noqa: S105 - an error code, not a credential
    """404: there is no such API token."""

    ADDON_TOKEN_NOT_REVOCABLE = "addon_token_not_revocable"  # noqa: S105 - an error code, not a credential
    """409: the token the add-on pairs with Home Assistant with can be replaced, but not revoked."""

    ADDON_ANNOUNCE_FAILED = "addon_announce_failed"
    """502: Home Assistant's Supervisor didn't confirm the new add-on token, so the old one still works."""

    AUTH_STORE_UNAVAILABLE = "auth_store_unavailable"
    """503: the account database can't be used, so no sign-in, session or API token is accepted. Hassette's log names
    the file."""

    NOT_AUTHENTICATED = "not_authenticated"
    """401: the request carried no valid credential."""

    JOB_NOT_REGISTERED = "job_not_registered"
    """409: the scheduled job has no live registration, or the scheduler that owns it has stopped."""

    INSTANCE_NOT_RUNNING = "instance_not_running"
    """409: the app instance exists but isn't running, so it takes no commands. Clears only once it starts: a
    disabled app waits for a start by hand or a config change, and one the ``--app`` filter excludes can't start
    without a flag change."""

    ENTITY_NOT_DECLARED = "entity_not_declared"
    """409: the running instance declares no entity with this key on this platform. Lasts until its
    declarations change."""

    VALIDATION_FAILED = "validation_failed"
    """422: a path, query, or body value failed validation."""

    BODY_TOO_LARGE = "body_too_large"
    """413: the request body exceeds the server's size limit."""

    NOT_FOUND = "not_found"
    """404: no resource exists at this path."""

    METHOD_NOT_ALLOWED = "method_not_allowed"
    """405: the path exists but does not accept this method."""

    HTTP_ERROR = "http_error"
    """Any other HTTP error; its status is the response status."""

    INTERNAL_ERROR = "internal_error"
    """500: an unexpected server error."""


OpenProblemCode = Annotated[ProblemCode | UnknownValue, LenientValue("ProblemCode")]


class ProblemDetail(BaseModel):
    """RFC 9457 problem details body returned, as ``application/problem+json``, for every web API error."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    type: str = "about:blank"
    """Problem type URI. Always ``about:blank``: ``code`` carries the specific meaning."""

    title: str
    """The HTTP reason phrase for ``status``."""

    status: int
    """The HTTP status code of the response."""

    detail: str
    """Human-readable explanation of this occurrence."""

    code: OpenProblemCode
    """Machine-readable reason for the error."""

    outcomes: list[InstanceOutcome] | None = None
    """For an app start, stop or reload: what it did to each instance it targeted. Absent from every other error,
    and from an app action rejected before it acted on any instance."""
