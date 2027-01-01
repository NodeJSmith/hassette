"""Unit tests for how ``WebAuth`` ends access."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import pytest

from hassette.testing.config import WEB_API_TEST_TOKEN
from hassette.web.auth.service import WebAuth
from hassette.web.auth.store import Credential
from tests.support.web_auth import TEST_PASSWORD, open_web_auth, start_session


@pytest.fixture
async def auth(tmp_path: Path) -> AsyncIterator[WebAuth]:
    opened = await open_web_auth(tmp_path)
    yield opened
    await opened.store.close()


async def session_credential(auth: WebAuth) -> Credential:
    credential = await auth.store.find_session(await start_session(auth))
    assert credential is not None
    return credential


async def token_credential(auth: WebAuth) -> Credential:
    credential = await auth.store.find_token(WEB_API_TEST_TOKEN)
    assert credential is not None
    return credential


def change_password(auth: WebAuth, _credential: Credential) -> Awaitable[None]:
    return auth.change_password("a new password", current_password=TEST_PASSWORD, session=None, trusted=False)


@pytest.mark.parametrize(
    ("make_credential", "end_access", "store_method"),
    [
        pytest.param(session_credential, WebAuth.sign_out, "end_session", id="sign-out"),
        pytest.param(session_credential, change_password, "change_password", id="password-change"),
        pytest.param(token_credential, WebAuth.revoke_token, "revoke_token", id="token-revocation"),
    ],
)
async def test_a_cancelled_caller_does_not_leave_revoked_connections_open(
    auth: WebAuth,
    monkeypatch: pytest.MonkeyPatch,
    make_credential: Callable[[WebAuth], Awaitable[Credential]],
    end_access: Callable[[WebAuth, Credential], Awaitable[object]],
    store_method: str,
) -> None:
    """Nothing checks a live connection's credential again, so one that isn't closed here stays open."""
    credential = await make_credential(auth)
    committed = asyncio.Event()
    release = asyncio.Event()
    closed = asyncio.Event()
    save = getattr(auth.store, store_method)

    async def save_then_wait(*args: object, **kwargs: object) -> object:
        result = await save(*args, **kwargs)
        committed.set()
        await release.wait()
        return result

    monkeypatch.setattr(auth.store, store_method, save_then_wait)

    with auth.connections.track(credential, closed.set):
        task = asyncio.ensure_future(end_access(auth, credential))
        await asyncio.wait_for(committed.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()

        await asyncio.wait_for(closed.wait(), timeout=2)
