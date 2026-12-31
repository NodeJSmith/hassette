"""``hassette account``: creating the account and resetting its password, from the server itself.

These open ``hassette-auth.db`` directly, so they work with no login and whether or not Hassette is running.
"""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated

from cyclopts import Parameter

from hassette.cli.client import load_client_config
from hassette.cli.client_errors import emit_usage_error
from hassette.cli.context import DEFAULT_CLI_CONTEXT, CLIContext, CLIContextParam
from hassette.cli.output import report
from hassette.cli.prompts import ask_new_password, ask_username
from hassette.exceptions import ConfigError
from hassette.exceptions.storage import AuthStoreUnavailableError
from hassette.web.auth.passwords import PasswordGate
from hassette.web.auth.store import AUTH_DB_FILENAME, AuthStore


def cmd_account_create(
    *,
    username: Annotated[str | None, Parameter(name=["--username"], help="The username to sign in with.")] = None,
    ctx: CLIContextParam = DEFAULT_CLI_CONTEXT,
) -> None:
    """Create the account for signing in to the web UI. Run this on the server."""
    path = auth_db_path(ctx)
    already_exists = f"There is already an account in {path}"
    if run_with_store(path, AuthStore.get_account, ctx) is not None:
        emit_usage_error(already_exists, json_mode=ctx.json_mode)
    name = ask_username(username, json_mode=ctx.json_mode)
    password = ask_new_password(json_mode=ctx.json_mode)

    async def create(store: AuthStore) -> bool:
        password_hash = await PasswordGate().hash(password)
        return await store.create_account(name, password_hash)

    if not run_with_store(path, create, ctx):
        emit_usage_error(already_exists, json_mode=ctx.json_mode)
    report(
        f"Created the account {name!r} in {path}",
        {"created": True, "username": name, "file": str(path)},
        json_mode=ctx.json_mode,
    )


def cmd_account_set_password(*, ctx: CLIContextParam = DEFAULT_CLI_CONTEXT) -> None:
    """Reset the account's password and sign out every browser. API tokens keep working. Run this on the server."""
    path = auth_db_path(ctx)
    no_account = (
        f"There is no account in {path}. If Hassette has one, it uses another data folder: run this with the same user "
        "and the same --config-dir or HASSETTE__DATA_DIR as the server."
    )
    # A missing file is never opened, which would create it.
    account = run_with_store(path, AuthStore.get_account, ctx) if path.exists() else None
    if account is None:
        emit_usage_error(no_account, json_mode=ctx.json_mode)
    password = ask_new_password(json_mode=ctx.json_mode)

    async def reset(store: AuthStore) -> bool:
        password_hash = await PasswordGate().hash(password)
        return await store.reset_password(password_hash)

    if not run_with_store(path, reset, ctx):
        emit_usage_error(no_account, json_mode=ctx.json_mode)
    report(
        f"Changed the password of {account.username!r} in {path} and signed out every browser",
        {"password_changed": True, "username": account.username, "file": str(path)},
        json_mode=ctx.json_mode,
    )


def auth_db_path(ctx: CLIContext) -> Path:
    """The account database in the data folder this shell's settings give."""
    try:
        return load_client_config(ctx).data_dir.resolve() / AUTH_DB_FILENAME
    except ConfigError as exc:
        emit_usage_error(f"Invalid configuration: {exc}", json_mode=ctx.json_mode)


def run_with_store[T](path: Path, work: Callable[[AuthStore], Awaitable[T]], ctx: CLIContext) -> T:
    """Open the account database, run ``work`` on it, and close it.

    Nothing may be asked from inside ``work``: ``asyncio.run()`` holds back Ctrl-C while a prompt blocks its loop.
    """

    async def run() -> T:
        store = AuthStore(path)
        await store.open()
        try:
            return await work(store)
        finally:
            await store.close()

    try:
        return asyncio.run(run())
    except AuthStoreUnavailableError as exc:
        emit_usage_error(str(exc), json_mode=ctx.json_mode)
