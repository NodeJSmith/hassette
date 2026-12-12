"""Login exchange endpoint for the Hassette Web API."""

from fastapi import APIRouter, Request, Response
from hassette_wire import ProblemCode, SessionRequest, SessionResponse

from hassette.web.auth.session import check_bearer_token, set_session_cookie
from hassette.web.auth.trusted_proxies import get_trusted_proxies
from hassette.web.dependencies import AuthDep, HassetteDep
from hassette.web.errors import WebApiError, problem_responses

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/session", response_model=SessionResponse, responses=problem_responses(ProblemCode.INVALID_TOKEN))
async def create_session(
    body: SessionRequest,
    request: Request,
    response: Response,
    hassette: HassetteDep,
    resolved_token: AuthDep,
) -> SessionResponse:
    """Exchange a bearer token for an `HttpOnly`/`SameSite=Strict` session cookie.

    Exempt from ``DefaultDenyMiddleware``'s default-deny by path (see
    ``web/middleware.py``'s ``EXEMPT_ROUTES``) -- this handler performs its own
    body-based token validation instead, since it's the one endpoint that must be
    reachable with zero prior credential (see design.md's Functional Requirements and
    the Edge Case "POST /api/auth/session with a correct token but no existing cookie").
    """
    if resolved_token is None or not check_bearer_token(body.token, resolved_token):
        raise WebApiError(ProblemCode.INVALID_TOKEN, "Invalid token")

    set_session_cookie(
        response,
        request,
        resolved_token,
        hassette.config.web_api.session_ttl,
        get_trusted_proxies(request.app.state),
    )
    return SessionResponse()
