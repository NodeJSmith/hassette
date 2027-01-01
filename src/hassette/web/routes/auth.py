"""Signing in and out, the account, and API tokens."""

from typing import Annotated

from fastapi import APIRouter, Path, Request, Response
from hassette_wire import (
    AccountResponse,
    ApiTokenInfo,
    AuthActionResponse,
    AuthStatusResponse,
    CreatedTokenResponse,
    CreateTokenRequest,
    PasswordChangeRequest,
    ProblemCode,
    SessionRequest,
    SetupRequest,
)

from hassette.web.auth import is_trusted_caller
from hassette.web.auth.addon import AddonPairing
from hassette.web.auth.service import WebAuth
from hassette.web.auth.session import (
    SESSION_COOKIE_NAME,
    clear_session_cookie,
    extract_bearer_token,
    set_session_cookie,
)
from hassette.web.auth.store import ApiToken, Credential
from hassette.web.auth.trusted_proxies import get_trusted_proxies
from hassette.web.dependencies import AccountManagerDep, AuthDep
from hassette.web.errors import WebApiError, problem_responses

MAX_SQLITE_INTEGER = 2**63 - 1
"""The largest id SQLite can look up; a larger one would be an error instead of a 404."""

TokenIdPath = Annotated[int, Path(ge=1, le=MAX_SQLITE_INTEGER)]

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/status", response_model=AuthStatusResponse)
async def get_status(request: Request, auth: AuthDep) -> AuthStatusResponse:
    """Say whether the server has its account, so a signed-out browser knows which page to show. Needs no credential."""
    exists = await auth.account_exists()
    return AuthStatusResponse(account_exists=exists, setup_code_required=not exists and not is_trusted_caller(request))


@router.post(
    "/setup",
    response_model=AuthActionResponse,
    responses=problem_responses(ProblemCode.ACCOUNT_EXISTS, ProblemCode.INVALID_SETUP_CODE),
)
async def set_up(body: SetupRequest, request: Request, response: Response, auth: AuthDep) -> AuthActionResponse:
    """Create the server's account and sign this browser in. Needs no credential, but does need the setup code."""
    session_id = await auth.set_up(body.username, body.password, body.setup_code, trusted=is_trusted_caller(request))
    if session_id is not None:
        set_session_cookie(response, request, session_id, get_trusted_proxies(request.app.state))
    return AuthActionResponse()


@router.post(
    "/session",
    response_model=AuthActionResponse,
    responses=problem_responses(ProblemCode.INVALID_CREDENTIALS, ProblemCode.SIGN_IN_PAUSED),
)
async def create_session(
    body: SessionRequest, request: Request, response: Response, auth: AuthDep
) -> AuthActionResponse:
    """Sign in with a username and password, in exchange for an `HttpOnly`/`SameSite=Strict` session cookie."""
    session_id = await auth.sign_in(body.username, body.password)
    set_session_cookie(response, request, session_id, get_trusted_proxies(request.app.state))
    return AuthActionResponse()


@router.delete("/session", response_model=AuthActionResponse)
async def delete_session(request: Request, response: Response, auth: AuthDep) -> AuthActionResponse:
    """Sign out: end the session whose cookie this request carries. Does nothing without one."""
    # Not caller.credential: a trusted proxy is let in before its cookie is looked at.
    session_id = request.cookies.get(SESSION_COOKIE_NAME)
    session = await auth.store.find_session(session_id) if session_id else None
    if session is not None:
        await auth.sign_out(session)
    clear_session_cookie(response)
    return AuthActionResponse()


@router.get("/account", response_model=AccountResponse, responses=problem_responses(ProblemCode.API_TOKEN_NOT_ALLOWED))
async def get_account(auth: AuthDep, caller: AccountManagerDep) -> AccountResponse:
    """Return the account's username, and what this caller can do with it."""
    account = await auth.store.get_account()
    return AccountResponse(
        username=None if account is None else account.username,
        signed_in=caller.credential is not None,
        current_password_required=not caller.trusted,
    )


@router.put(
    "/account/password",
    response_model=AuthActionResponse,
    responses=problem_responses(
        ProblemCode.INVALID_CREDENTIALS,
        ProblemCode.API_TOKEN_NOT_ALLOWED,
        ProblemCode.NO_ACCOUNT,
        ProblemCode.SIGN_IN_PAUSED,
    ),
)
async def change_password(body: PasswordChangeRequest, auth: AuthDep, caller: AccountManagerDep) -> AuthActionResponse:
    """Change the password. Every other signed-in browser is signed out, and API tokens keep working."""
    await auth.change_password(
        body.new_password, current_password=body.current_password, session=caller.credential, trusted=caller.trusted
    )
    return AuthActionResponse()


@router.get(
    "/tokens", response_model=list[ApiTokenInfo], responses=problem_responses(ProblemCode.API_TOKEN_NOT_ALLOWED)
)
async def list_tokens(auth: AuthDep, _caller: AccountManagerDep) -> list[ApiTokenInfo]:
    """List the API tokens, oldest first, without their values."""
    return [token_info(token, auth.addon) for token in await auth.store.list_tokens()]


@router.post(
    "/tokens", response_model=CreatedTokenResponse, responses=problem_responses(ProblemCode.API_TOKEN_NOT_ALLOWED)
)
async def create_token(body: CreateTokenRequest, auth: AuthDep, _caller: AccountManagerDep) -> CreatedTokenResponse:
    """Create an API token with full access and no expiry. This response is the only time its value is shown."""
    value, token = await auth.store.create_token(body.name)
    return CreatedTokenResponse(token=value, info=token_info(token, auth.addon))


@router.delete(
    "/tokens/current",
    response_model=AuthActionResponse,
    responses=problem_responses(ProblemCode.API_TOKEN_NOT_FOUND, ProblemCode.ADDON_TOKEN_NOT_REVOCABLE),
)
async def revoke_current_token(request: Request, auth: AuthDep) -> AuthActionResponse:
    """Revoke the API token this request was sent with, as `hassette logout` does."""
    # Not the gate's outcome: with sign-in off, everyone is let in before their token is looked at.
    presented = extract_bearer_token(request.headers)
    if presented is None:
        raise WebApiError(ProblemCode.API_TOKEN_NOT_FOUND, "This request wasn't sent with an API token")
    token = await auth.store.find_token(presented)
    if token is None:
        raise WebApiError(ProblemCode.NOT_AUTHENTICATED, "This API token doesn't work, so there is nothing to revoke")
    return await revoke(auth, token)


@router.delete(
    "/tokens/{token_id}",
    response_model=AuthActionResponse,
    responses=problem_responses(
        ProblemCode.API_TOKEN_NOT_ALLOWED, ProblemCode.API_TOKEN_NOT_FOUND, ProblemCode.ADDON_TOKEN_NOT_REVOCABLE
    ),
)
async def revoke_token(token_id: TokenIdPath, auth: AuthDep, _caller: AccountManagerDep) -> AuthActionResponse:
    """Revoke an API token at once, closing any live connection it opened."""
    return await revoke(auth, Credential("token", token_id))


@router.post(
    "/addon-token/replace",
    response_model=AuthActionResponse,
    responses=problem_responses(
        ProblemCode.API_TOKEN_NOT_ALLOWED, ProblemCode.API_TOKEN_NOT_FOUND, ProblemCode.ADDON_ANNOUNCE_FAILED
    ),
)
async def replace_addon_token(auth: AuthDep, _caller: AccountManagerDep) -> AuthActionResponse:
    """Give Home Assistant a new token for the add-on, and revoke the old one once it has it."""
    if auth.addon is None:
        raise WebApiError(ProblemCode.API_TOKEN_NOT_FOUND, "Hassette isn't running as the Home Assistant add-on")
    await auth.addon.replace()
    return AuthActionResponse()


def token_info(token: ApiToken, addon: AddonPairing | None) -> ApiTokenInfo:
    """The token as the list shows it. Outside the add-on nothing uses the add-on token, so it's revocable too."""
    return ApiTokenInfo(
        id=token.id,
        name=token.name,
        created_at=token.created_at,
        last_used_at=token.last_used_at,
        replaceable=token.is_addon and addon is not None,
    )


async def revoke(auth: WebAuth, token: Credential) -> AuthActionResponse:
    """Revoke ``token``, unless it's the one the running add-on is paired with."""
    if auth.addon is not None and await auth.store.is_addon_token(token):
        raise WebApiError(
            ProblemCode.ADDON_TOKEN_NOT_REVOCABLE,
            "The add-on's token can't be revoked. Replace it on the Account page.",
        )
    if not await auth.revoke_token(token):
        raise WebApiError(ProblemCode.API_TOKEN_NOT_FOUND, "There is no API token with this id")
    return AuthActionResponse()
