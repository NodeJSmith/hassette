"""RFC 9457 problem details for every error response under ``/api``.

Every error body is ``application/problem+json`` carrying a :class:`~hassette_wire.ProblemCode`
in its ``code`` member. Routes raise :class:`WebApiError`; FastAPI's own and Starlette's routing
``HTTPException``s, request validation errors, ``DatabaseUnavailableError``, ``AuthStoreUnavailableError``,
and unhandled exceptions are converted by the handlers here; the auth gate's and the body limit's responses
call :func:`problem_response` directly. Nothing else in ``hassette.web`` builds an error body, and
``tests/unit/web/test_error_mechanism_guard.py`` enforces that.

The two probes, ``/api/health/ready`` and ``/api/telemetry/status``, answer 503 with their own
status models rather than problem bodies, and nothing here touches them.

This module must not import ``hassette.core`` (``web`` sits below ``core`` in ``LAYERS``,
``tools/check_module_boundaries.py``).
"""

from collections.abc import Callable, Mapping, Sequence
from logging import getLogger
from typing import Any

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.utils import is_body_allowed_for_status_code
from hassette_wire import InstanceOutcome, ProblemCode, ProblemDetail
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from hassette.exceptions import DatabaseUnavailableError
from hassette.exceptions.storage import AuthStoreUnavailableError
from hassette.utils.exception_utils import validation_summary

LOGGER = getLogger(__name__)

PROBLEM_MEDIA_TYPE = "application/problem+json"

CODE_STATUS: Mapping[ProblemCode, int] = {
    ProblemCode.INVALID_APP_KEY: 400,
    ProblemCode.APP_NOT_FOUND: 404,
    ProblemCode.INSTANCE_NOT_FOUND: 404,
    ProblemCode.BOOTSTRAP_NOT_RELEASED: 409,
    ProblemCode.APP_BLOCKED: 409,
    ProblemCode.RELOAD_CONFIG_INVALID: 409,
    ProblemCode.NEEDS_RESTART: 409,
    ProblemCode.ACTION_FAILED: 500,
    ProblemCode.DATABASE_UNAVAILABLE: 503,
    ProblemCode.HOME_ASSISTANT_UNAVAILABLE: 503,
    ProblemCode.SOURCE_NOT_FOUND: 404,
    ProblemCode.PATH_TRAVERSAL: 403,
    ProblemCode.SOURCE_UNAVAILABLE: 500,
    ProblemCode.INVALID_CREDENTIALS: 401,
    ProblemCode.INVALID_SETUP_CODE: 401,
    ProblemCode.NOT_AUTHENTICATED: 401,
    ProblemCode.SIGN_IN_PAUSED: 429,
    ProblemCode.ACCOUNT_EXISTS: 409,
    ProblemCode.NO_ACCOUNT: 409,
    ProblemCode.API_TOKEN_NOT_ALLOWED: 403,
    ProblemCode.API_TOKEN_NOT_FOUND: 404,
    ProblemCode.ADDON_TOKEN_NOT_REVOCABLE: 409,
    ProblemCode.ADDON_ANNOUNCE_FAILED: 502,
    ProblemCode.AUTH_STORE_UNAVAILABLE: 503,
    ProblemCode.JOB_NOT_REGISTERED: 409,
    ProblemCode.INSTANCE_NOT_RUNNING: 409,
    ProblemCode.ENTITY_NOT_DECLARED: 409,
    ProblemCode.VALIDATION_FAILED: 422,
    ProblemCode.BODY_TOO_LARGE: 413,
    ProblemCode.NOT_FOUND: 404,
    ProblemCode.METHOD_NOT_ALLOWED: 405,
    ProblemCode.INTERNAL_ERROR: 500,
}
"""The one HTTP status each code is sent with. ``http_error`` is absent: it carries the status of
whatever unmapped ``HTTPException`` produced it.

Only ``invalid_credentials``, ``invalid_setup_code`` and ``not_authenticated`` may map to 401.
``DefaultDenyMiddleware`` counts every outgoing 401 as a failed authentication attempt, so any other
401 code would inflate that count.
"""

GLOBAL_CODES: frozenset[ProblemCode] = frozenset(
    {
        ProblemCode.NOT_FOUND,
        ProblemCode.METHOD_NOT_ALLOWED,
        ProblemCode.HTTP_ERROR,
        ProblemCode.INTERNAL_ERROR,
        ProblemCode.NOT_AUTHENTICATED,
        ProblemCode.AUTH_STORE_UNAVAILABLE,
        ProblemCode.BODY_TOO_LARGE,
        ProblemCode.VALIDATION_FAILED,
    }
)
"""Codes any route can produce (routing, middleware, request validation, unhandled errors).

They are documented once in the error catalog and never listed in a route's ``x-problem-codes``.
"""

CODE_DESCRIPTIONS: Mapping[ProblemCode, str] = {
    ProblemCode.INVALID_APP_KEY: "the app key is not a valid app key",
    ProblemCode.APP_NOT_FOUND: "no app with this key is configured",
    ProblemCode.INSTANCE_NOT_FOUND: "the app's current config has no instance with this name",
    ProblemCode.BOOTSTRAP_NOT_RELEASED: "app bootstrap prerequisites are not ready yet (retry later)",
    ProblemCode.APP_BLOCKED: "the app is left out by only_apps or --app (not retryable)",
    ProblemCode.RELOAD_CONFIG_INVALID: "the configuration on disk is invalid, so no app was reloaded",
    ProblemCode.NEEDS_RESTART: "a targeted instance needs a hassette restart; nothing was done to it (not retryable)",
    ProblemCode.ACTION_FAILED: "the action failed on at least one targeted instance",
    ProblemCode.DATABASE_UNAVAILABLE: "the database could not be read",
    ProblemCode.HOME_ASSISTANT_UNAVAILABLE: "Home Assistant could not be read",
    ProblemCode.SOURCE_NOT_FOUND: "the app's source file does not exist",
    ProblemCode.PATH_TRAVERSAL: "the app's source path resolves outside its app directory",
    ProblemCode.SOURCE_UNAVAILABLE: "the app's source file could not be read",
    ProblemCode.INVALID_CREDENTIALS: "the username or password is wrong",
    ProblemCode.INVALID_SETUP_CODE: "the setup code isn't the one in the startup log",
    ProblemCode.SIGN_IN_PAUSED: "too many wrong passwords; `Retry-After` says how long to wait",
    ProblemCode.ACCOUNT_EXISTS: "the server already has its account",
    ProblemCode.NO_ACCOUNT: "the server has no account yet",
    ProblemCode.API_TOKEN_NOT_ALLOWED: "an API token can't manage the account or other tokens",
    ProblemCode.API_TOKEN_NOT_FOUND: "there is no such API token",
    ProblemCode.ADDON_TOKEN_NOT_REVOCABLE: "the add-on's own token can be replaced, but not revoked",
    ProblemCode.ADDON_ANNOUNCE_FAILED: "Supervisor didn't confirm the new add-on token, so the old one still works",
    ProblemCode.JOB_NOT_REGISTERED: (
        "the job has no live registration, its app is stopping, or its scheduler isn't running"
    ),
    ProblemCode.INSTANCE_NOT_RUNNING: "the app instance exists but isn't running",
    ProblemCode.ENTITY_NOT_DECLARED: "the instance declares no such entity",
}
"""OpenAPI response-description clause for each operation-specific code."""

STATUS_TITLES: Mapping[int, str] = {
    400: "Bad Request",
    401: "Unauthorized",
    402: "Payment Required",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    406: "Not Acceptable",
    407: "Proxy Authentication Required",
    408: "Request Timeout",
    409: "Conflict",
    410: "Gone",
    411: "Length Required",
    412: "Precondition Failed",
    413: "Content Too Large",
    414: "URI Too Long",
    415: "Unsupported Media Type",
    416: "Range Not Satisfiable",
    417: "Expectation Failed",
    418: "I'm a Teapot",
    421: "Misdirected Request",
    422: "Unprocessable Content",
    423: "Locked",
    424: "Failed Dependency",
    425: "Too Early",
    426: "Upgrade Required",
    428: "Precondition Required",
    429: "Too Many Requests",
    431: "Request Header Fields Too Large",
    451: "Unavailable For Legal Reasons",
    500: "Internal Server Error",
    501: "Not Implemented",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Gateway Timeout",
    505: "HTTP Version Not Supported",
    506: "Variant Also Negotiates",
    507: "Insufficient Storage",
    508: "Loop Detected",
    510: "Not Extended",
    511: "Network Authentication Required",
}
"""``title`` for each 4xx/5xx status: the RFC 9110 reason phrase, or the IANA registry phrase where
RFC 9110 defines none.

A literal table rather than ``http.HTTPStatus`` because Python renamed several phrases in 3.13
(413, 422), and both the response body and ``openapi.json`` must be identical on every supported
Python. ``418`` uses its RFC 2324 phrase, since RFC 9110 only marks it unused.
"""

FALLBACK_TITLE = "Error"
"""``title`` for a status outside :data:`STATUS_TITLES`."""

FALLBACK_CODES: Mapping[int, ProblemCode] = {404: ProblemCode.NOT_FOUND, 405: ProblemCode.METHOD_NOT_ALLOWED}
"""Code for an ``HTTPException`` that isn't a :class:`WebApiError`. Any other status gets ``http_error``."""

DATABASE_UNAVAILABLE_DETAIL = "Database unavailable"
"""Constant ``detail`` for ``database_unavailable``; storage error text never reaches the client."""

AUTH_STORE_UNAVAILABLE_DETAIL = "Hassette can't read its account database. Its log names the file and how to fix it."
"""Constant ``detail`` for ``auth_store_unavailable``."""

INTERNAL_ERROR_DETAIL = "Internal Server Error"
"""Constant ``detail`` for unhandled exceptions; exception text never reaches the client."""

PROBLEM_CODES_KEY = "x-problem-codes"
"""OpenAPI response extension listing the operation-specific codes a route can send with that status."""

_SCHEMA_REF_PREFIX = "#/components/schemas/"
_PROBLEM_DETAIL_REF = f"{_SCHEMA_REF_PREFIX}{ProblemDetail.__name__}"
_FASTAPI_VALIDATION_ERROR_SCHEMA = "HTTPValidationError"
_VALIDATION_ERROR_REF = f"{_SCHEMA_REF_PREFIX}{_FASTAPI_VALIDATION_ERROR_SCHEMA}"
_FASTAPI_VALIDATION_SCHEMAS = (_FASTAPI_VALIDATION_ERROR_SCHEMA, "ValidationError")


class WebApiError(HTTPException):
    """An error a route raises; becomes a problem body with ``code`` and the code's fixed status.

    Subclasses Starlette's ``HTTPException`` so one handler serves this and the framework's own
    ``HTTPException``s. ``outcomes``, set only by an app start, stop or reload that acted on an
    instance, becomes the body's ``outcomes`` member.
    """

    def __init__(
        self,
        code: ProblemCode,
        detail: str,
        headers: Mapping[str, str] | None = None,
        *,
        outcomes: Sequence[InstanceOutcome] | None = None,
    ) -> None:
        if code not in CODE_STATUS:
            raise ValueError(f"{code!r} has no fixed status and can't be raised by a route")
        super().__init__(status_code=CODE_STATUS[code], detail=detail, headers=headers)
        self.code = code
        self.outcomes = outcomes


def app_not_found(app_key: str, *, outcomes: list[InstanceOutcome] | None = None) -> WebApiError:
    """Build the 404 error raised when no app is registered under ``app_key``.

    ``outcomes`` lists what an app action did before it found the app gone.
    """
    return WebApiError(ProblemCode.APP_NOT_FOUND, f"App {app_key!r} not found", outcomes=outcomes)


def instance_not_found(app_key: str, instance_name: str) -> WebApiError:
    """Build the 404 error raised when ``app_key``'s config has no instance named ``instance_name``."""
    return WebApiError(ProblemCode.INSTANCE_NOT_FOUND, f"Instance {instance_name!r} not found for app {app_key!r}")


def source_not_found(app_key: str) -> WebApiError:
    """Build the 404 error raised when an app's source file cannot be found."""
    return WebApiError(ProblemCode.SOURCE_NOT_FOUND, f"Source file not found for app {app_key!r}")


def problem_response(
    code: ProblemCode,
    detail: str,
    *,
    status: int | None = None,
    headers: Mapping[str, str] | None = None,
    outcomes: Sequence[InstanceOutcome] | None = None,
) -> JSONResponse:
    """Build the ``application/problem+json`` response for ``code``. The only error-body builder.

    ``status`` defaults to the code's status in :data:`CODE_STATUS`; only the ``http_error``
    fallback passes one. ``outcomes`` is omitted from the body when ``None``.
    """
    resolved_status = CODE_STATUS[code] if status is None else status
    body = ProblemDetail(
        title=STATUS_TITLES.get(resolved_status, FALLBACK_TITLE),
        status=resolved_status,
        detail=detail,
        code=code,
        outcomes=list(outcomes) if outcomes is not None else None,
    )
    return JSONResponse(
        # Leave out only an absent ``outcomes``; an outcome's own ``reason: null`` stays, as on a 200 body.
        body.model_dump(mode="json", exclude=None if body.outcomes is not None else {"outcomes"}),
        status_code=resolved_status,
        headers=headers,
        media_type=PROBLEM_MEDIA_TYPE,
    )


def problem_responses(*codes: ProblemCode) -> dict[int | str, dict[str, Any]]:
    """Declare a route's operation-specific error codes for OpenAPI, grouped by status.

    Each status gets ``ProblemDetail`` as its model, a description with one clause per code, and
    the codes themselves under ``x-problem-codes``. Global codes (:data:`GLOBAL_CODES`) are
    rejected: the error catalog documents them once for every route.
    """
    by_status: dict[int, list[ProblemCode]] = {}
    for code in codes:
        if code in GLOBAL_CODES:
            raise ValueError(f"{code!r} is a global code; don't declare it per route")
        status_codes = by_status.setdefault(CODE_STATUS[code], [])
        if code not in status_codes:
            status_codes.append(code)

    return {
        status: {
            "model": ProblemDetail,
            "description": "; ".join(f"`{code}`: {CODE_DESCRIPTIONS[code]}" for code in status_codes),
            PROBLEM_CODES_KEY: [str(code) for code in status_codes],
        }
        for status, status_codes in sorted(by_status.items())
    }


def validation_detail(errors: Sequence[Any]) -> str:
    """Summarize a request's validation errors, never repeating the rejected input."""
    return f"Validation failed: {validation_summary(errors)}"


async def http_exception_handler(request: Request, exc: HTTPException) -> Response:  # noqa: ARG001
    """Convert any ``HTTPException`` (a route's :class:`WebApiError` or the framework's) to a problem body."""
    headers = exc.headers
    if not is_body_allowed_for_status_code(exc.status_code):
        return Response(status_code=exc.status_code, headers=headers)
    if isinstance(exc, WebApiError):
        return problem_response(exc.code, exc.detail, headers=headers, outcomes=exc.outcomes)
    code = FALLBACK_CODES.get(exc.status_code, ProblemCode.HTTP_ERROR)
    return problem_response(code, exc.detail, status=exc.status_code, headers=headers)


async def validation_exception_handler(request: Request, exc: RequestValidationError) -> Response:  # noqa: ARG001
    """Convert FastAPI's request validation 422 to a ``validation_failed`` problem body."""
    return problem_response(ProblemCode.VALIDATION_FAILED, validation_detail(exc.errors()))


async def database_unavailable_handler(request: Request, exc: DatabaseUnavailableError) -> Response:
    """Convert a database read failure that reached the route boundary to ``database_unavailable``.

    Routes that can still answer without the failed query (partial data at 200, or a probe's own
    503 status body) catch ``DatabaseUnavailableError`` themselves; anything that escapes means
    the request can't be served.

    Answers through :func:`http_exception_handler` as a route-raised :class:`WebApiError` rather
    than calling :func:`problem_response` directly, so the test-time declared-code check that
    wraps ``http_exception_handler`` (``tests/support/problem_codes.py``) also sees this code and
    fails any route that lets it escape without declaring it.
    """
    LOGGER.warning("Database unavailable on %s %s", request.method, request.url.path, exc_info=exc)
    return await http_exception_handler(
        request, WebApiError(ProblemCode.DATABASE_UNAVAILABLE, DATABASE_UNAVAILABLE_DETAIL)
    )


def auth_store_unavailable_response() -> JSONResponse:
    """The 503 for a caller whose access depends on the account database while it can't be used.

    Not a 401: the Home Assistant integration takes a 401 as a rejected token and stops, and recovers from a 503.
    """
    return problem_response(ProblemCode.AUTH_STORE_UNAVAILABLE, AUTH_STORE_UNAVAILABLE_DETAIL)


async def auth_store_unavailable_handler(request: Request, exc: AuthStoreUnavailableError) -> Response:  # noqa: ARG001
    """Convert an account database failure in an auth route. ``AuthStore`` has already logged it."""
    return auth_store_unavailable_response()


async def unhandled_exception_handler(request: Request, exc: Exception) -> Response:
    """Log an unhandled exception with its request, then answer with a constant ``internal_error``.

    Runs in Starlette's ``ServerErrorMiddleware``, outside CORS, so the 500 carries no CORS
    headers. Starlette re-raises after this returns, and uvicorn logs it again to its own stderr
    handler; this record is the one that reaches hassette's log and the web UI.
    """
    LOGGER.error("Unhandled exception on %s %s", request.method, request.url.path, exc_info=exc)
    return problem_response(ProblemCode.INTERNAL_ERROR, INTERNAL_ERROR_DETAIL)


def install_problem_handlers(app: FastAPI) -> None:
    """Register the handlers that turn every error into a problem body.

    Uses the ``exception_handler`` decorator rather than ``add_exception_handler``: the latter's
    signature types every handler's exception parameter as plain ``Exception``.
    """
    app.exception_handler(HTTPException)(http_exception_handler)
    app.exception_handler(RequestValidationError)(validation_exception_handler)
    app.exception_handler(DatabaseUnavailableError)(database_unavailable_handler)
    app.exception_handler(AuthStoreUnavailableError)(auth_store_unavailable_handler)
    app.exception_handler(Exception)(unhandled_exception_handler)


def install_problem_openapi(app: FastAPI) -> None:
    """Make ``app.openapi()`` describe every error response as ``application/problem+json``.

    FastAPI's documented extension point for post-processing the generated document: the bound
    ``openapi`` is replaced with one that rewrites the generated schema once and caches it.
    """
    generate: Callable[[], dict[str, Any]] = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            app.openapi_schema = rewrite_problem_openapi(generate())
        return app.openapi_schema

    app.openapi = openapi  # pyright: ignore[reportAttributeAccessIssue]


def rewrite_problem_openapi(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return ``document`` with problem responses under ``application/problem+json``.

    - A response whose schema references ``ProblemDetail`` moves to ``application/problem+json``.
    - FastAPI's automatic ``HTTPValidationError`` 422 becomes a ``ProblemDetail`` problem response.
    - The ``HTTPValidationError`` and ``ValidationError`` components are removed.

    Matching is on schema references, never on status: the readiness and telemetry-status probe
    503s are status models and must stay ``application/json``.
    """
    paths = {
        path: {method: rewrite_operation(operation) for method, operation in operations.items()}
        for path, operations in document.get("paths", {}).items()
    }
    components = dict(document.get("components", {}))
    schemas = {
        name: schema
        for name, schema in components.get("schemas", {}).items()
        if name not in _FASTAPI_VALIDATION_SCHEMAS
    }
    components["schemas"] = schemas
    return {**document, "paths": paths, "components": components}


def rewrite_operation(operation: Any) -> Any:
    """Return ``operation`` with every response passed through ``rewrite_response``.

    Values that are not operation mappings, or carry no ``responses``, are returned unchanged.
    """
    if not isinstance(operation, Mapping) or "responses" not in operation:
        return operation
    responses = {status: rewrite_response(response) for status, response in operation["responses"].items()}
    return {**operation, "responses": responses}


def rewrite_response(response: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy of ``response`` whose error content is served as ``application/problem+json``.

    FastAPI's validation-error schema is replaced by the problem-detail schema; a response that already
    references the problem-detail schema keeps it under the problem media type. Others are copied as is.
    """
    content: Mapping[str, Any] = response.get("content", {})
    refs = {schema_ref(media) for media in content.values()}
    if _VALIDATION_ERROR_REF in refs:
        problem_content = {PROBLEM_MEDIA_TYPE: {"schema": {"$ref": _PROBLEM_DETAIL_REF}}}
        return {**response, "content": problem_content}
    if _PROBLEM_DETAIL_REF in refs:
        problem_content = {PROBLEM_MEDIA_TYPE: content["application/json"]}
        return {**response, "content": problem_content}
    return dict(response)


def schema_ref(media: Mapping[str, Any]) -> str | None:
    """Return the ``$ref`` target of a media entry's schema, or ``None`` when it has none."""
    return media.get("schema", {}).get("$ref")
