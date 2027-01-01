"""Asking for usernames, passwords and tokens: at a terminal, or from standard input in a script."""

import getpass
import sys
from collections.abc import Callable

from hassette_wire import MAX_PASSWORD_LENGTH, MAX_USERNAME_LENGTH, MIN_PASSWORD_LENGTH

import hassette.cli.output as cli_output
from hassette.cli.client_errors import emit_usage_error


def ask_username(username: str | None, *, json_mode: bool) -> str:
    """``--username``, or the answer to a prompt at a terminal."""
    if username is None:
        if not sys.stdin.isatty():
            emit_usage_error("--username is required when the password comes from standard input", json_mode=json_mode)
        # input() would print its prompt to stdout, which holds only the result.
        cli_output.stderr_console.print("Username: ", end="", highlight=False)
        username = answer_or_exit(input, json_mode=json_mode)
    username = username.strip()
    if not username:
        emit_usage_error("The username can't be empty", json_mode=json_mode)
    if len(username) > MAX_USERNAME_LENGTH:
        emit_usage_error(f"The username can't be over {MAX_USERNAME_LENGTH} characters", json_mode=json_mode)
    return username


def ask_secret(label: str, *, json_mode: bool) -> str:
    """A password or token: typed at a hidden prompt, or read from standard input when that isn't a terminal."""
    if sys.stdin.isatty():
        secret = answer_or_exit(lambda: getpass.getpass(f"{label}: "), json_mode=json_mode)
    else:
        secret = sys.stdin.read().rstrip("\r\n")
    if not secret:
        emit_usage_error(f"The {label.lower()} can't be empty", json_mode=json_mode)
    return secret


def ask_password(label: str = "Password", *, json_mode: bool) -> str:
    """A password no longer than the server accepts."""
    password = ask_secret(label, json_mode=json_mode)
    if len(password) > MAX_PASSWORD_LENGTH:
        emit_usage_error(f"The password can't be over {MAX_PASSWORD_LENGTH} characters", json_mode=json_mode)
    return password


def ask_new_password(*, json_mode: bool) -> str:
    """A new password, typed twice at a terminal."""
    password = ask_password("New password", json_mode=json_mode)
    if len(password) < MIN_PASSWORD_LENGTH:
        emit_usage_error(f"The password needs at least {MIN_PASSWORD_LENGTH} characters", json_mode=json_mode)
    if sys.stdin.isatty() and ask_secret("New password again", json_mode=json_mode) != password:
        emit_usage_error("The two passwords don't match", json_mode=json_mode)
    return password


def answer_or_exit(ask: Callable[[], str], *, json_mode: bool) -> str:
    """The answer ``ask`` returns; a prompt closed with Ctrl-D is a usage error."""
    try:
        return ask()
    except EOFError:
        emit_usage_error("Nothing was entered", json_mode=json_mode)
