"""``hassette login`` and ``hassette logout``: saving an API token for a server on this computer."""

import socket
from typing import Annotated

from cyclopts import Parameter
from hassette_wire import (
    MAX_TOKEN_NAME_LENGTH,
    ApiTokenInfo,
    AuthActionResponse,
    AuthStatusResponse,
    CreatedTokenResponse,
    CreateTokenRequest,
    SessionRequest,
    SystemStatusResponse,
)
from rich.markup import escape
from yarl import URL

import hassette.cli.output as cli_output
from hassette.cli.client import HassetteCLIClient, load_client_config
from hassette.cli.client_errors import emit_usage_error
from hassette.cli.context import DEFAULT_CLI_CONTEXT, CLIContext, CLIContextParam
from hassette.cli.exceptions import SavedLoginsError
from hassette.cli.logins import SavedLogin, SavedLogins, load_logins, save_logins
from hassette.cli.output import report
from hassette.cli.prompts import ask_password, ask_secret, ask_username
from hassette.cli.target import (
    AUTHORIZATION_CONFLICT_MESSAGE,
    SAVED_LOGIN_SOURCE,
    ResolvedCredential,
    ServerTarget,
    configured_credential,
    connection_with,
    header_safe_credential,
    resolve_server_target,
)
from hassette.config.config import HassetteConfig
from hassette.exceptions import ConfigError, FatalError

SESSION_PATH = "/api/auth/session"
STATUS_PATH = "/api/auth/status"
TOKENS_PATH = "/api/auth/tokens"
CURRENT_TOKEN_PATH = f"{TOKENS_PATH}/current"
HEALTH_PATH = "/api/health"

UrlArg = Annotated[
    str | None,
    Parameter(help="The server's address, such as http://nas:8126. Omit for the server a plain command would use."),
]


def cmd_login(
    url: UrlArg = None,
    *,
    username: Annotated[str | None, Parameter(name=["--username"], help="The account's username.")] = None,
    with_token: Annotated[
        bool,
        Parameter(
            name=["--with-token"],
            help="Save an API token made in the web UI, instead of signing in with a username and password.",
            negative=[],
        ),
    ] = False,
    ctx: CLIContextParam = DEFAULT_CLI_CONTEXT,
) -> None:
    """Sign in to a Hassette server and save the login on this computer."""
    try:
        config, target = resolve_target(url, ctx)
        if configured := configured_credential(config):
            emit_usage_error(
                f"A token is already configured in {configured.source}, and it would be used instead of the login. "
                "Remove it, then log in.",
                json_mode=ctx.json_mode,
            )
        if URL(target.base_url).user is not None:
            emit_usage_error(AUTHORIZATION_CONFLICT_MESSAGE, json_mode=ctx.json_mode)
        logins = load_logins()
        previous = logins.get(target.base_url)
        if with_token:
            if username is not None:
                emit_usage_error("--username and --with-token can't be used together", json_mode=ctx.json_mode)
            token = save_pasted_token(config, target, logins, ctx)
        else:
            token = sign_in_and_save(config, target, logins, username, ctx)
    except (ConfigError, FatalError) as exc:
        emit_usage_error(str(exc), json_mode=ctx.json_mode)

    if previous is not None and previous.created_by_login and previous.token != token:
        revoke_saved_token(config, target, previous, ctx, what="the token from your last login")

    setting_decides = bool(config.cli.server_url and config.cli.server_url.strip())
    note = (
        "Commands without --server-url still go to the server in cli.server_url."
        if setting_decides
        else "Commands without --server-url now go there."
    )
    report(
        f"Logged in to {target.display_url}. {note}",
        {"server": target.display_url, "logged_in": True, "default": not setting_decides},
        json_mode=ctx.json_mode,
    )


def cmd_logout(url: UrlArg = None, *, ctx: CLIContextParam = DEFAULT_CLI_CONTEXT) -> None:
    """Delete a saved login, and revoke its token if `hassette login` made it."""
    try:
        config, target = resolve_target(url, ctx)
        logins = load_logins()
        login = logins.get(target.base_url)
        if login is None:
            emit_usage_error(f"There is no saved login for {target.display_url}", json_mode=ctx.json_mode)
        save_logins(logins.without_login(target.base_url))
    except (ConfigError, FatalError) as exc:
        emit_usage_error(str(exc), json_mode=ctx.json_mode)

    if login.created_by_login:
        revoked = revoke_saved_token(config, target, login, ctx, what="the login's token")
    else:
        revoked = False
        cli_output.stderr_console.print(
            "The token you pasted still works. Revoke it on the server's Account page if nothing else uses it.",
            highlight=False,
        )
    report(
        f"Logged out of {target.display_url}.",
        {"server": target.display_url, "logged_in": False, "token_revoked": revoked},
        json_mode=ctx.json_mode,
    )


def resolve_target(url: str | None, ctx: CLIContext) -> tuple[HassetteConfig, ServerTarget]:
    """The config, and the server that ``url``, or a plain command, means.

    Raises:
        ConfigError: The config is invalid.
        FatalError: The URL is unusable, or the saved logins can't be read.
    """
    if url is not None and ctx.server_url is not None:
        emit_usage_error("Give the server as an argument or with --server-url, not both", json_mode=ctx.json_mode)
    config = load_client_config(ctx)
    target = resolve_server_target(config, server_url_flag=url or ctx.server_url, verify_ssl_flag=ctx.verify_ssl)
    return config, target


def sign_in_and_save(
    config: HassetteConfig, target: ServerTarget, logins: SavedLogins, username: str | None, ctx: CLIContext
) -> str:
    """Sign in with a username and password, trade the session for an API token, and save and return the token.

    The password is never stored.

    Raises:
        SavedLoginsError: The login couldn't be saved. The new token has been revoked, or a warning said it wasn't.
    """
    client = connect(config, target, None, ctx)
    try:
        if not client.get(STATUS_PATH, AuthStatusResponse).account_exists:
            emit_usage_error(
                f"{target.display_url} has no account yet. Open it in a browser to create one, or make an API token on "
                "its Account page and run `hassette login --with-token`.",
                json_mode=ctx.json_mode,
            )
        credentials = SessionRequest(
            username=ask_username(username, json_mode=ctx.json_mode),
            password=ask_password(json_mode=ctx.json_mode),
        )
        # The session cookie this sets is what the next requests are sent with.
        client.post(SESSION_PATH, AuthActionResponse, body=credentials)
        try:
            created = client.post(TOKENS_PATH, CreatedTokenResponse, body=CreateTokenRequest(name=token_name()))
            new_logins = logins.with_login(target.base_url, new_login(created.token, ctx))
            save_or_revoke(client, target, created.info, new_logins)
            return created.token
        finally:
            client.try_delete(SESSION_PATH)
    finally:
        client.close()


def save_or_revoke(client: HassetteCLIClient, target: ServerTarget, token: ApiTokenInfo, logins: SavedLogins) -> None:
    """Save ``logins``; when that fails, revoke the new token, which nobody could use or find again."""
    try:
        save_logins(logins)
    except SavedLoginsError:
        problem = client.try_delete(f"{TOKENS_PATH}/{token.id}")
        if problem is not None:
            warn_not_revoked(target, f"the new token {token.name!r}", problem)
        raise


def save_pasted_token(config: HassetteConfig, target: ServerTarget, logins: SavedLogins, ctx: CLIContext) -> str:
    """Check a token made in the web UI against the server, then save and return it.

    Raises:
        FatalError: The token can't be sent as a header, or the login couldn't be saved.
    """
    credential = header_safe_credential(ask_secret("API token", json_mode=ctx.json_mode).strip(), "the token you gave")
    client = connect(config, target, credential, ctx)
    try:
        client.get(HEALTH_PATH, SystemStatusResponse, tolerate_503=True)
    finally:
        client.close()
    save_logins(logins.with_login(target.base_url, new_login(credential.token, ctx, created_by_login=False)))
    return credential.token


def new_login(token: str, ctx: CLIContext, *, created_by_login: bool = True) -> SavedLogin:
    """The login to save for ``token``, remembering ``--no-verify-ssl``."""
    return SavedLogin(token=token, created_by_login=created_by_login, verify_ssl=ctx.verify_ssl is not False)


def revoke_saved_token(
    config: HassetteConfig, target: ServerTarget, login: SavedLogin, ctx: CLIContext, *, what: str
) -> bool:
    """Revoke a token ``hassette login`` made, warning when that fails. Returns whether it no longer works."""
    client = connect(
        config, target, ResolvedCredential(login.token, SAVED_LOGIN_SOURCE, verify_ssl=login.verify_ssl), ctx
    )
    try:
        problem = client.try_delete(CURRENT_TOKEN_PATH)
    finally:
        client.close()
    if problem is not None:
        warn_not_revoked(target, what, problem)
    return problem is None


def warn_not_revoked(target: ServerTarget, what: str, problem: str) -> None:
    """Say that a token still works, and where to revoke it."""
    cli_output.stderr_console.print(
        f"[bold yellow]Warning:[/bold yellow] couldn't revoke {escape(what)} ({escape(problem)}). It still works "
        f"on {target.display_url} until you revoke it on the Account page there.",
        highlight=False,
    )


def connect(
    config: HassetteConfig, target: ServerTarget, credential: ResolvedCredential | None, ctx: CLIContext
) -> HassetteCLIClient:
    """A client for exactly this server and credential."""
    return HassetteCLIClient(
        config,
        json_mode=ctx.json_mode,
        debug_mode=ctx.debug_mode,
        connection=connection_with(target, credential, verify_ssl_flag=ctx.verify_ssl),
    )


def token_name() -> str:
    """What the token list calls a token this computer's login made."""
    return f"hassette login on {socket.gethostname()}"[:MAX_TOKEN_NAME_LENGTH]
