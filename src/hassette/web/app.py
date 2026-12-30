"""FastAPI application factory for the Hassette Web API."""

import re
import typing
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from hassette_wire import ProblemCode
from starlette.convertors import Convertor, register_url_convertor
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, Response

from hassette.web.auth.trusted_proxies import (
    EMPTY_TRUSTED_PROXY_SET,
    TrustedProxySet,
    get_trusted_proxies,
)
from hassette.web.body_limit import RequestBodySizeLimitMiddleware
from hassette.web.errors import WebApiError, install_problem_handlers, install_problem_openapi
from hassette.web.middleware import API_PREFIX, DefaultDenyMiddleware, FailedAuthTracker
from hassette.web.routes.apps import router as apps_router
from hassette.web.routes.auth import router as auth_router
from hassette.web.routes.bus import router as bus_router
from hassette.web.routes.calls import router as calls_router
from hassette.web.routes.config import router as config_router
from hassette.web.routes.counters import router as counters_router
from hassette.web.routes.diagnostics import router as diagnostics_router
from hassette.web.routes.entities import router as entities_router
from hassette.web.routes.executions import router as executions_router
from hassette.web.routes.health import router as health_router
from hassette.web.routes.logs import router as logs_router
from hassette.web.routes.scheduler import router as scheduler_router
from hassette.web.routes.telemetry import router as telemetry_router
from hassette.web.routes.timeline import router as timeline_router
from hassette.web.routes.ws import router as ws_router
from hassette.web.spa import SPA_ASSETS_DIR, SPA_INDEX_FILE, load_spa_shell, resolve_base
from hassette.web.utils import peer_address

if typing.TYPE_CHECKING:
    from hassette import Hassette

_STATIC_DIR = Path(__file__).parent / "static"
_SPA_DIR = _STATIC_DIR / "spa"

_STATIC_EXTENSIONS = frozenset(
    {
        ".js",
        ".css",
        ".ico",
        ".png",
        ".svg",
        ".map",
        ".json",
        ".woff",
        ".woff2",
        ".txt",
        ".webmanifest",
    }
)

_CORS_ALLOW_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
_CORS_ALLOW_HEADERS = ("Authorization", "Content-Type", "Accept", "Origin", "X-Requested-With")

SPA_PATH_CONVERTOR = "hassette_spa_path"
"""Path convertor for the SPA catch-all: any path except ``/api`` and ``/api/...``."""


class SpaPathConvertor(Convertor[str]):
    """Matches every path except the API prefix.

    Unknown ``/api`` paths get the router's own 404 (and real 405s survive) whether or not the SPA is served.
    """

    regex = rf"(?!{re.escape(API_PREFIX.removeprefix('/'))}(?:/|$)).*"

    def convert(self, value: str) -> str:
        """Return the matched path unchanged."""
        return value

    def to_string(self, value: str) -> str:
        """Return the path unchanged, for URL building."""
        return value


# Starlette keeps convertors in one module-level registry shared by every app in the process, with
# no per-app scope. So this registers once at import (not per create_fastapi_app() call) under a
# hassette-specific key; re-registration would be idempotent, and only routes that name the key
# are affected.
register_url_convertor(SPA_PATH_CONVERTOR, SpaPathConvertor())


def create_fastapi_app(
    hassette: "Hassette",
    auth_token: str | None = None,
    trusted_proxies: TrustedProxySet | None = None,
) -> FastAPI:
    """Build the FastAPI app serving the web API and WebSocket, plus the SPA when the UI is enabled.

    Args:
        hassette: The running instance, stored on ``app.state`` for route dependencies.
        auth_token: Credential required on API requests, or ``None`` when auth is not configured.
        trusted_proxies: Proxies whose forwarded headers are honored; defaults to none.

    Returns:
        The configured application with problem handlers, middleware, and routers installed.
    """
    app = FastAPI(
        title="Hassette Web API",
        docs_url=f"{API_PREFIX}/docs",
        openapi_url=f"{API_PREFIX}/openapi.json",
    )
    install_problem_handlers(app)
    install_problem_openapi(app)
    app.state.hassette = hassette
    app.state.auth_token = auth_token
    app.state.trusted_proxies = trusted_proxies or EMPTY_TRUSTED_PROXY_SET
    app.state.failed_auth = FailedAuthTracker()

    # Starlette wraps middleware so the LAST one added is OUTERMOST: it sees the request first and
    # the response last. Each comment below gives only that middleware's placement reason.

    # Innermost of the auth/CORS stack, so CORSMiddleware can answer a genuine preflight before this
    # rejects it with an opaque 401 (test_cors_preflight_gets_cors_response_not_opaque_401).
    app.add_middleware(DefaultDenyMiddleware)

    # Outside DefaultDeny, so an oversized body is refused before auth runs (POST /api/auth/session is
    # credential-free); inside CORS, so the 413 carries CORS headers instead of an opaque network error.
    app.add_middleware(RequestBodySizeLimitMiddleware)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(hassette.config.web_api.cors_origins),
        allow_credentials=True,
        allow_methods=_CORS_ALLOW_METHODS,
        allow_headers=_CORS_ALLOW_HEADERS,
    )

    # API routes
    app.include_router(health_router, prefix=API_PREFIX)
    app.include_router(apps_router, prefix=API_PREFIX)
    app.include_router(auth_router, prefix=API_PREFIX)
    app.include_router(logs_router, prefix=API_PREFIX)
    app.include_router(calls_router, prefix=API_PREFIX)
    app.include_router(timeline_router, prefix=API_PREFIX)
    app.include_router(diagnostics_router, prefix=API_PREFIX)
    app.include_router(executions_router, prefix=API_PREFIX)
    app.include_router(bus_router, prefix=API_PREFIX)
    app.include_router(config_router, prefix=API_PREFIX)
    app.include_router(counters_router, prefix=API_PREFIX)
    app.include_router(entities_router, prefix=API_PREFIX)
    app.include_router(ws_router, prefix=API_PREFIX)
    app.include_router(telemetry_router, prefix=API_PREFIX)
    app.include_router(scheduler_router, prefix=API_PREFIX)

    # SPA serving (Preact). A bad build (no index.html or assets/, unreadable, or marker-less) logs ERROR inside
    # load_spa_shell and mounts no SPA routes, so a stale build costs the UI but never the API.
    shell = load_spa_shell(_SPA_DIR) if hassette.config.web_api.run_ui and _SPA_DIR.exists() else None
    if shell is not None:
        app.mount("/assets", StaticFiles(directory=str(_SPA_DIR / SPA_ASSETS_DIR)), name="spa-assets")
        index_file = (_SPA_DIR / SPA_INDEX_FILE).resolve()

        # Out of the schema: an HTML route, and the OpenAPI document must not depend on run_ui.
        @app.get(f"/{{path:{SPA_PATH_CONVERTOR}}}", include_in_schema=False)
        async def spa_catch_all(path: str, request: Request) -> Response:  # pyright: ignore[reportUnusedFunction]
            """Serve the SPA shell, with this request's ``<base href>``, for client-side routing.

            Static files in the SPA build output (e.g., hassette-logo.png) are served directly, except
            ``index.html`` itself, which always goes through the shell renderer. Other static-looking
            paths get a 404. API paths never reach this route (see ``SpaPathConvertor``).
            """
            # is_file() first: it returns False for a path resolve() would raise on (an embedded NUL).
            # It's guarded because on 3.12/3.13 it can itself raise (ENAMETOOLONG for a segment over
            # NAME_MAX); 3.14 returns False, so treating OSError as "not a file" matches every version.
            # index.html is excluded so every response serving the shell gets its base substituted.
            raw = _SPA_DIR / path
            try:
                is_file = raw.is_file()
            except OSError:
                is_file = False
            if is_file:
                candidate = raw.resolve()
                if candidate != index_file and candidate.is_relative_to(_SPA_DIR.resolve()):
                    return FileResponse(str(candidate))

            last_segment = path.rsplit("/", 1)[-1]
            is_static = any(last_segment.endswith(ext) for ext in _STATIC_EXTENSIONS)
            if is_static:
                raise WebApiError(ProblemCode.NOT_FOUND, f"/{path} not found")

            client_address = peer_address(request)
            resolution = resolve_base(
                request.headers,
                client_address,
                get_trusted_proxies(request.app.state),
                auth_enabled=hassette.config.web_api.auth_enabled,
            )
            return shell.render(resolution, client_address)

    return app
