"""FastAPI dependency injection helpers for the Hassette Web API."""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, TypedDict, TypeGuard

from fastapi import Depends, Path, Query, Request
from hassette_wire import LogLevel, ProblemCode, QueryAuthor, QuerySourceTier

from hassette.schemas.query_constants import MAX_QUERY_LIMIT
from hassette.types.types import APP_SOURCE_TIER, LOG_LEVELS
from hassette.web.auth import AuthOutcome
from hassette.web.auth.service import WebAuth, get_web_auth
from hassette.web.errors import WebApiError

if TYPE_CHECKING:
    from hassette import Hassette
    from hassette.core.database.queries.query_service import DatabaseQueryService
    from hassette.core.runtime_query_service import RuntimeQueryService
    from hassette.core.scheduler_service import SchedulerService


VALID_LOG_LEVEL_NAMES: frozenset[str] = frozenset(LOG_LEVELS)

MAX_APP_KEY_LENGTH = 128
VALID_APP_KEY = re.compile(rf"^[a-zA-Z_][a-zA-Z0-9_.]{{0,{MAX_APP_KEY_LENGTH - 1}}}$")

SQLITE_MIN_INTEGER = -(2**63)
SQLITE_MAX_INTEGER = 2**63 - 1
"""SQLite's largest integer. Binding a larger one raises ``OverflowError``, so an integer parameter that reaches a
query, and has no tighter cap of its own, uses it as its ``le=``."""

# Shared query/path parameter annotations — annotate route parameters with these instead of
# repeating the `Query(...)`/`Path(...)` call in every signature.
AppKeyPath = Annotated[str, Path(description="Use `__hassette__` to query framework-internal actor telemetry.")]
"""App key path parameter; also accepts the framework-internal ``__hassette__`` actor."""
RowIdPath = Annotated[int, Path(ge=SQLITE_MIN_INTEGER, le=SQLITE_MAX_INTEGER)]
"""Database row id path parameter, such as a listener's or job's. An id no row has, negative ones included, answers
empty; only one SQLite can't hold is refused."""
InstanceNameQuery = Annotated[
    str | None, Query(description="App instance name. Omit for every instance of the app. Needs an app_key.")
]
"""Instance filter shared by the telemetry and log routes; a name no row carries answers empty."""
SinceQuery = Annotated[float | None, Query(allow_inf_nan=False)]
"""Lower time bound (epoch seconds); rejects NaN and infinity."""
SourceTierQuery = Annotated[
    QuerySourceTier,
    Query(
        description="Filter by source tier. 'app' excludes framework internals. "
        "'framework' returns only internal actors. 'all' returns everything."
    ),
]
"""Source-tier filter shared by the telemetry routes; each route chooses its own default (usually ``"app"``).

Log routes filter by ``AuthorQuery`` instead.
"""
AuthorQuery = Annotated[
    QueryAuthor | None,
    Query(
        description="Filter log lines by who wrote them. Omit for the default view: app-authored lines plus "
        "framework lines at WARNING and above. 'all' returns every line; 'app' or 'framework' returns only "
        "that author's lines."
    ),
]
"""Author filter shared by the log routes; ``None`` applies the default view (see ``log_author_clause``)."""
UntilQuery = Annotated[float | None, Query(allow_inf_nan=False, description="Only records at or before this time.")]
LogAppKeyQuery = Annotated[
    str | None, Query(description="Only this app's records. `__hassette__` selects the records no app owns.")
]
LogSearchQuery = Annotated[
    str | None,
    Query(
        max_length=500,
        description="Only records whose message, call stack, traceback, function, logger, file name, app key or "
        "running handler or job contains this text, ignoring the case of ASCII letters.",
    ),
]
LimitQuery = Annotated[int, Query(ge=1, le=MAX_QUERY_LIMIT)]
"""Row limit, capped at ``MAX_QUERY_LIMIT``."""


def is_log_level(name: str) -> TypeGuard[LogLevel]:
    """Whether ``name`` is one of the five standard level names. Case-sensitive: upper-case input first."""
    return name in VALID_LOG_LEVEL_NAMES


def require_valid_app_key(app_key: str) -> None:
    """Reject a malformed ``app_key`` path parameter with ``invalid_app_key``.

    Attach it as ``dependencies=[Depends(require_valid_app_key)]``. A route with a request body calls it
    directly instead: a dependency's error is raised before the body's 422, so it would win when both the
    key and the body are invalid.
    """
    if not VALID_APP_KEY.match(app_key):
        raise WebApiError(ProblemCode.INVALID_APP_KEY, f"Invalid app_key: {app_key!r}")


def require_app_key_for_instance(app_key: str | None, instance_name: str | None) -> None:
    """Raise 422 for an ``instance_name`` with no ``app_key``: instance names are only unique within an app."""
    if instance_name is not None and app_key is None:
        raise WebApiError(ProblemCode.VALIDATION_FAILED, "instance_name requires app_key")


def get_hassette(request: Request) -> "Hassette":
    """Return the Hassette instance attached to the app at construction."""
    return request.app.state.hassette


def get_runtime(request: Request) -> "RuntimeQueryService":
    """Return the service that answers live runtime queries (status, apps, WebSocket clients)."""
    return get_hassette(request).runtime_query_service


def get_telemetry(request: Request) -> "DatabaseQueryService":
    """Return the service that queries the persisted database."""
    return get_hassette(request).database_query_service


def get_scheduler(request: Request) -> "SchedulerService":
    """Return the framework scheduler service, which owns every app's scheduled jobs."""
    return get_hassette(request).scheduler_service


def get_auth(request: Request) -> WebAuth:
    """Return the app's ``WebAuth``; raises ``AuthStoreUnavailableError`` for an app built without one."""
    return get_web_auth(request.app.state)


def require_account_access(request: Request) -> AuthOutcome:
    """Return how the caller got in, rejecting an API token.

    A token that could make others or change the password could replace itself before it was revoked. Don't use this on
    ``EXEMPT_ROUTES``: the gate doesn't check them, so it sets no outcome.
    """
    outcome: AuthOutcome = request.state.auth_outcome
    if outcome.credential is not None and outcome.credential.kind == "token":
        raise WebApiError(ProblemCode.API_TOKEN_NOT_ALLOWED, "An API token can't manage the account or API tokens")
    return outcome


# Shared dependency type aliases — import these instead of re-defining locally.
HassetteDep = Annotated["Hassette", Depends(get_hassette)]
RuntimeDep = Annotated["RuntimeQueryService", Depends(get_runtime)]
TelemetryDep = Annotated["DatabaseQueryService", Depends(get_telemetry)]
SchedulerDep = Annotated["SchedulerService", Depends(get_scheduler)]
AuthDep = Annotated[WebAuth, Depends(get_auth)]
AccountManagerDep = Annotated[AuthOutcome, Depends(require_account_access)]
"""A signed-in browser or a trusted proxy. A route that takes it declares ``api_token_not_allowed``."""


class TelemetryFilterKwargs(TypedDict):
    """Keyword arguments accepted by every per-app ``DatabaseQueryService`` filter method."""

    instance_name: str | None
    since: float | None
    source_tier: QuerySourceTier


@dataclass
class TelemetryFilters:
    """The instance/time/tier query parameters shared by the per-app telemetry routes.

    Declared once here and injected via ``TelemetryFiltersDep`` so a route signature names the
    filter set instead of restating all three parameters. FastAPI flattens a dependency's
    parameters into the operation, so the OpenAPI schema is the same as declaring them inline.
    """

    instance_name: InstanceNameQuery = None
    since: SinceQuery = None
    source_tier: SourceTierQuery = APP_SOURCE_TIER

    def query_kwargs(self) -> TelemetryFilterKwargs:
        """Splat into a ``DatabaseQueryService`` method that accepts these three filters."""
        return {
            "instance_name": self.instance_name,
            "since": self.since,
            "source_tier": self.source_tier,
        }


TelemetryFiltersDep = Annotated[TelemetryFilters, Depends()]
