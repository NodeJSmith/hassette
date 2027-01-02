"""Unit tests for pairing the add-on with Home Assistant (spec 193, D5).

A local server plays Supervisor's ``/discovery``, so what is announced, and when, is observed directly.
"""

import asyncio
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import patch

import pytest
from aiohttp import web
from hassette_wire import ProblemCode

from hassette.web.auth import addon as addon_module
from hassette.web.auth.addon import AddonPairing
from hassette.web.auth.service import WebAuth
from hassette.web.auth.store import Credential
from hassette.web.errors import WebApiError
from tests.support.web_auth import open_web_auth

PORT = 8126
OLD_TOKEN = "from-an-earlier-version"


@dataclass
class FakeSupervisor:
    """Answers each announcement with the next of ``replies``, then with 200."""

    url: str = ""
    replies: list[int | Callable[[], Awaitable[None]]] = field(default_factory=list)
    announced: list[dict] = field(default_factory=list)
    authorization: str | None = None
    on_announce: Callable[[str], Awaitable[None]] | None = None

    @property
    def tokens(self) -> list[str]:
        return [payload["config"]["auth_token"] for payload in self.announced]

    async def handle(self, request: web.Request) -> web.Response:
        payload = await request.json()
        self.announced.append(payload)
        self.authorization = request.headers.get("Authorization")
        if self.on_announce is not None:
            await self.on_announce(payload["config"]["auth_token"])
        reply = self.replies.pop(0) if self.replies else 200
        if callable(reply):
            await reply()
            return web.Response()
        return web.Response(status=reply, text="supervisor says no" if reply != 200 else "{}")


@pytest.fixture
async def supervisor(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeSupervisor]:
    monkeypatch.setenv("SUPERVISOR_TOKEN", "supervisor-secret")
    fake = FakeSupervisor()
    app = web.Application()
    app.router.add_post("/discovery", fake.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    host, port = runner.addresses[0][:2]
    fake.url = f"http://{host}:{port}"
    yield fake
    await runner.cleanup()


@pytest.fixture
async def auth(tmp_path: Path) -> AsyncIterator[WebAuth]:
    web_auth = await open_web_auth(tmp_path / "data")
    yield web_auth
    await web_auth.store.close()


@pytest.fixture
def legacy_file(tmp_path: Path) -> Path:
    return tmp_path / ".web_api_token"


@pytest.fixture
def pairing(auth: WebAuth, supervisor: FakeSupervisor, legacy_file: Path) -> AddonPairing:
    return AddonPairing(
        auth.store, auth.connections, PORT, supervisor_url=supervisor.url, legacy_token_file=legacy_file
    )


async def current_token(auth: WebAuth) -> str:
    token = await auth.store.get_addon_token()
    assert token is not None
    return token.secret


class TestPrepareToken:
    async def test_takes_over_the_file_an_earlier_version_left(
        self, pairing: AddonPairing, auth: WebAuth, legacy_file: Path
    ) -> None:
        """A paired integration still has this token, so upgrading must not change it."""
        legacy_file.write_text(f"{OLD_TOKEN}\n", encoding="utf-8")  # noqa: ASYNC240

        await pairing.prepare_token()

        assert await current_token(auth) == OLD_TOKEN
        assert not legacy_file.exists()  # noqa: ASYNC240

    @pytest.mark.parametrize("content", [None, b"", b"\xff\xfe\xfa"], ids=["missing", "empty", "undecodable"])
    async def test_makes_one_without_a_usable_file(
        self, pairing: AddonPairing, auth: WebAuth, legacy_file: Path, content: bytes | None
    ) -> None:
        if content is not None:
            legacy_file.write_bytes(content)  # noqa: ASYNC240

        await pairing.prepare_token()

        assert (await current_token(auth)).startswith("hassette_")

    async def test_keeps_the_same_token_on_the_next_start(
        self, pairing: AddonPairing, auth: WebAuth, legacy_file: Path
    ) -> None:
        await pairing.prepare_token()
        first = await current_token(auth)
        legacy_file.write_text("a leftover", encoding="utf-8")  # noqa: ASYNC240

        await pairing.prepare_token()

        assert await current_token(auth) == first
        assert not legacy_file.exists()  # noqa: ASYNC240


class TestAnnounce:
    async def test_tells_supervisor_how_to_reach_hassette(
        self, pairing: AddonPairing, auth: WebAuth, supervisor: FakeSupervisor
    ) -> None:
        await pairing.prepare_token()

        await pairing.announce_current()

        assert supervisor.announced == [
            {
                "service": "hassette",
                "config": {"host": socket.gethostname(), "port": PORT, "auth_token": await current_token(auth)},
            }
        ]
        assert supervisor.authorization == "Bearer supervisor-secret"

    async def test_a_failure_is_only_logged(
        self, pairing: AddonPairing, supervisor: FakeSupervisor, caplog: pytest.LogCaptureFixture
    ) -> None:
        await pairing.prepare_token()
        supervisor.replies = [500]

        await pairing.announce_current()

        assert "Couldn't announce hassette" in caplog.text
        assert "HTTP 500: supervisor says no" in caplog.text


class TestReplace:
    @pytest.fixture(autouse=True)
    async def paired(self, pairing: AddonPairing, legacy_file: Path) -> None:
        legacy_file.write_text(OLD_TOKEN, encoding="utf-8")  # noqa: ASYNC240
        await pairing.prepare_token()

    async def test_both_tokens_work_until_supervisor_has_the_new_one(
        self, pairing: AddonPairing, auth: WebAuth, supervisor: FakeSupervisor
    ) -> None:
        """The integration asks the user for a token if its own is rejected before a new one is announced."""
        worked: list[bool] = []

        async def check_both(new: str) -> None:
            worked.append(await auth.store.find_token(new) is not None)
            worked.append(await auth.store.find_token(OLD_TOKEN) is not None)

        supervisor.on_announce = check_both

        await pairing.replace()

        assert worked == [True, True]
        assert await auth.store.find_token(OLD_TOKEN) is None
        assert supervisor.tokens == [await current_token(auth)]

    async def test_closes_the_old_tokens_connections(self, pairing: AddonPairing, auth: WebAuth) -> None:
        old = await auth.store.find_token(OLD_TOKEN)
        assert old is not None
        closed: list[str] = []
        with (
            auth.connections.track(old, lambda: closed.append("addon")),
            auth.connections.track(Credential("token", 1), lambda: closed.append("other")),
        ):
            await pairing.replace()

        assert closed == ["addon"]

    @pytest.mark.parametrize("status", [400, 502])
    async def test_an_unconfirmed_token_is_dropped_after_the_old_one_is_announced_again(
        self, pairing: AddonPairing, auth: WebAuth, supervisor: FakeSupervisor, status: int
    ) -> None:
        supervisor.replies = [status]

        with pytest.raises(WebApiError) as exc_info:
            await pairing.replace()

        assert exc_info.value.code is ProblemCode.ADDON_ANNOUNCE_FAILED
        assert await current_token(auth) == OLD_TOKEN

        new, again = supervisor.tokens
        assert again == OLD_TOKEN
        assert await auth.store.find_token(new) is None

    async def test_with_no_clear_answer_at_all_both_keep_working_until_the_next_announcement(
        self, pairing: AddonPairing, auth: WebAuth, supervisor: FakeSupervisor
    ) -> None:
        async def never_answer() -> None:
            await asyncio.sleep(30)

        supervisor.replies = [never_answer, 503]
        with (
            patch.object(addon_module, "ANNOUNCE_TIMEOUT", addon_module.aiohttp.ClientTimeout(total=0.5)),
            pytest.raises(WebApiError),
        ):
            await pairing.replace()

        new = supervisor.tokens[0]
        assert await auth.store.find_token(new) is not None
        assert await auth.store.find_token(OLD_TOKEN) is not None
        assert len([t for t in await auth.store.list_tokens() if t.is_addon]) == 1

        await pairing.announce_current()

        assert supervisor.tokens[-1] == OLD_TOKEN
        assert await auth.store.find_token(new) is None

    async def test_replacing_again_continues_an_unconfirmed_replacement(
        self, pairing: AddonPairing, auth: WebAuth, supervisor: FakeSupervisor
    ) -> None:
        """Home Assistant may already have the unconfirmed token, so another try must not end it."""
        # Two failed tries, each announcing the new token and then the old one.
        supervisor.replies = [502, 503, 400, 503]
        with pytest.raises(WebApiError):
            await pairing.replace()
        unconfirmed = supervisor.tokens[0]

        with pytest.raises(WebApiError):
            await pairing.replace()
        assert await auth.store.find_token(unconfirmed) is not None

        await pairing.replace()

        assert supervisor.tokens[-1] == unconfirmed
        assert await current_token(auth) == unconfirmed
        assert await auth.store.find_token(OLD_TOKEN) is None
