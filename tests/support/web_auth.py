"""A real ``WebAuth`` on a temporary account database, for tests of the web API's sign-in."""

import asyncio
import threading
from collections.abc import Coroutine, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

from argon2 import PasswordHasher

from hassette.testing.config import WEB_API_TEST_TOKEN
from hassette.web.auth.passwords import PasswordGate
from hassette.web.auth.service import WebAuth
from hassette.web.auth.store import AUTH_DB_FILENAME, AuthStore, insert_token, now_seconds

TEST_USERNAME = "jess"
TEST_PASSWORD = "correct horse"

FAST_HASHER = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
"""Hashes in microseconds, so tests that sign in stay fast."""


def run_in_thread[T](work: Coroutine[Any, Any, T]) -> T:
    """Run a coroutine to completion on a loop of its own, whether or not the caller is inside one.

    The store works from any loop: aiosqlite answers each call on the loop that made it.
    """
    results: list[T] = []
    thread = threading.Thread(target=lambda: results.append(asyncio.run(work)))
    thread.start()
    thread.join()
    if not results:
        raise RuntimeError("the coroutine failed; its traceback is above")
    return results[0]


async def open_web_auth(data_dir: Path, *, account: bool = True) -> WebAuth:
    """An open ``WebAuth`` holding ``WEB_API_TEST_TOKEN`` as an API token, and the test account unless told not to."""
    auth = WebAuth(AuthStore(data_dir / AUTH_DB_FILENAME))
    auth.passwords = PasswordGate()
    auth.passwords.hasher = FAST_HASHER
    await auth.store.open()
    await auth.store.write(
        lambda conn: insert_token(conn, "test token", WEB_API_TEST_TOKEN, role="user", created_at=now_seconds())
    )
    if account:
        await auth.store.create_account(TEST_USERNAME, FAST_HASHER.hash(TEST_PASSWORD))
    return auth


def seed_api_token(data_dir: Path, token: str) -> None:
    """Put an API token in the account database a server is about to start with."""

    async def seed() -> bool:
        store = AuthStore(data_dir / AUTH_DB_FILENAME)
        await store.open()
        await store.write(lambda conn: insert_token(conn, "seeded", token, role="user", created_at=now_seconds()))
        await store.close()
        return True

    run_in_thread(seed())


def make_web_auth(data_dir: Path, *, account: bool = True) -> WebAuth:
    """:func:`open_web_auth` for a sync fixture. Close it with ``auth.store.force_close()``."""
    return run_in_thread(open_web_auth(data_dir, account=account))


async def start_session(auth: WebAuth) -> str:
    """Sign the test account in and return the session cookie's value."""
    account = await auth.store.get_account()
    assert account is not None
    session_id = await auth.store.create_session(account.password_hash)
    assert session_id is not None
    return session_id


def make_session(auth: WebAuth) -> str:
    """:func:`start_session` for a sync test."""
    return run_in_thread(start_session(auth))


def sign_in_body(password: str = TEST_PASSWORD) -> dict[str, str]:
    """The ``POST /api/auth/session`` body for the test account."""
    return {"username": TEST_USERNAME, "password": password}


@contextmanager
def patch_now(*, offset: int) -> Iterator[None]:
    """Shift the account database's clock by ``offset`` seconds."""
    with patch("hassette.web.auth.store.now_seconds", side_effect=lambda: now_seconds() + offset):
        yield
