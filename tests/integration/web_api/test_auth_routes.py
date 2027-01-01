"""Integration tests for the auth routes: setup, signing in and out, the account, and API tokens (spec 193)."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from hassette_wire import ProblemCode
from httpx2 import ASGITransport, AsyncClient, Response

from hassette.testing.config import WEB_API_TEST_TOKEN
from hassette.web.app import create_fastapi_app
from hassette.web.auth.addon import AddonPairing
from hassette.web.auth.service import WebAuth
from hassette.web.auth.session import SESSION_COOKIE_NAME
from hassette.web.auth.store import ADDON_TOKEN_NAME, Credential
from tests.support.web_auth import TEST_PASSWORD, TEST_USERNAME, make_web_auth, sign_in_body, start_session
from tests.support.web_mocks import LOOPBACK, trusted_proxy_set

from .conftest import AUTH_SESSION_PATH, CONFIG_PATH

STATUS_PATH = "/api/auth/status"
SETUP_PATH = "/api/auth/setup"
ACCOUNT_PATH = "/api/auth/account"
PASSWORD_PATH = "/api/auth/account/password"
TOKENS_PATH = "/api/auth/tokens"
CURRENT_TOKEN_PATH = "/api/auth/tokens/current"
REPLACE_PATH = "/api/auth/addon-token/replace"

NEW_PASSWORD = "a brand new one"
BEARER = {"Authorization": f"Bearer {WEB_API_TEST_TOKEN}"}
WRONG_GUESSES_ALLOWED = 10


def assert_problem(response: Response, status: int, code: ProblemCode) -> None:
    assert (response.status_code, response.json()["code"]) == (status, code), response.text


def client_for(hassette, auth: WebAuth, *, trusted: bool = False) -> AsyncClient:
    """A client of a fresh app, seen as a trusted proxy or as a stranger."""
    app = create_fastapi_app(hassette, auth=auth, trusted_proxies=trusted_proxy_set(LOOPBACK) if trusted else None)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.fixture
def empty_auth(tmp_path: Path) -> Iterator[WebAuth]:
    """A ``WebAuth`` with no account yet."""
    auth = make_web_auth(tmp_path, account=False)
    yield auth
    auth.store.force_close()


@pytest.fixture
async def browser(auth_client: AsyncClient, web_auth: WebAuth) -> AsyncClient:
    """A signed-in browser."""
    auth_client.cookies.set(SESSION_COOKIE_NAME, await start_session(web_auth))
    return auth_client


@pytest.fixture
async def sidebar(auth_hassette, web_auth: WebAuth) -> AsyncIterator[AsyncClient]:
    """A visitor through a trusted proxy, such as the add-on's sidebar."""
    async with client_for(auth_hassette, web_auth, trusted=True) as client:
        yield client


class TestSetup:
    """The account can be created once, by someone who can read the startup log or comes through a trusted proxy."""

    async def test_setup_code_creates_the_account_and_signs_in(self, auth_hassette, empty_auth: WebAuth) -> None:
        code = empty_auth.make_setup_code()
        async with client_for(auth_hassette, empty_auth) as client:
            before = (await client.get(STATUS_PATH)).json()
            created = await client.post(SETUP_PATH, json=sign_in_body() | {"setup_code": f" {code}\n"})
            after = (await client.get(STATUS_PATH)).json()
            signed_in = await client.get(CONFIG_PATH)

        assert before == {"account_exists": False, "setup_code_required": True}
        assert created.status_code == 200
        assert after == {"account_exists": True, "setup_code_required": False}
        assert signed_in.status_code == 200

    @pytest.mark.parametrize("code", [None, "", "guess", "é"])
    async def test_without_the_code_nothing_is_created(self, auth_hassette, empty_auth: WebAuth, code) -> None:
        empty_auth.make_setup_code()
        async with client_for(auth_hassette, empty_auth) as client:
            response = await client.post(SETUP_PATH, json=sign_in_body() | {"setup_code": code})

        assert_problem(response, 401, ProblemCode.INVALID_SETUP_CODE)
        assert not await empty_auth.account_exists()

    async def test_no_code_works_when_none_was_printed(self, auth_hassette, empty_auth: WebAuth) -> None:
        async with client_for(auth_hassette, empty_auth) as client:
            response = await client.post(SETUP_PATH, json=sign_in_body() | {"setup_code": ""})

        assert_problem(response, 401, ProblemCode.INVALID_SETUP_CODE)

    async def test_code_stops_working_once_the_account_exists(self, auth_hassette, empty_auth: WebAuth) -> None:
        body = sign_in_body() | {"setup_code": empty_auth.make_setup_code()}
        async with client_for(auth_hassette, empty_auth) as client:
            await client.post(SETUP_PATH, json=body)
            again = await client.post(SETUP_PATH, json=body | {"username": "intruder"})

        assert_problem(again, 409, ProblemCode.ACCOUNT_EXISTS)

    async def test_trusted_proxy_needs_no_code_and_gets_no_session(self, auth_hassette, empty_auth: WebAuth) -> None:
        empty_auth.make_setup_code()
        async with client_for(auth_hassette, empty_auth, trusted=True) as client:
            status = (await client.get(STATUS_PATH)).json()
            created = await client.post(SETUP_PATH, json=sign_in_body())

        assert status["setup_code_required"] is False
        assert created.status_code == 200
        assert "set-cookie" not in created.headers

    async def test_trusted_proxy_presenting_a_bad_token_is_not_trusted(self, auth_hassette, empty_auth) -> None:
        async with client_for(auth_hassette, empty_auth, trusted=True) as client:
            response = await client.post(SETUP_PATH, json=sign_in_body(), headers={"Authorization": "Bearer nope"})

        assert_problem(response, 401, ProblemCode.INVALID_SETUP_CODE)

    async def test_short_password_is_refused_without_repeating_it(self, sidebar: AsyncClient) -> None:
        response = await sidebar.post(SETUP_PATH, json=sign_in_body("sh0rt"))

        assert_problem(response, 422, ProblemCode.VALIDATION_FAILED)
        assert "sh0rt" not in response.text


class TestSignInAndOut:
    @pytest.mark.parametrize(
        "body",
        [sign_in_body("wrong"), {"username": "someone else", "password": TEST_PASSWORD}],
        ids=["password", "name"],
    )
    async def test_wrong_credentials_look_the_same(self, auth_client: AsyncClient, body: dict[str, str]) -> None:
        response = await auth_client.post(AUTH_SESSION_PATH, json=body)

        assert_problem(response, 401, ProblemCode.INVALID_CREDENTIALS)
        assert response.json()["detail"] == "Wrong username or password"
        assert "set-cookie" not in response.headers

    async def test_signing_out_ends_the_session_not_just_the_cookie(
        self, auth_client: AsyncClient, web_auth: WebAuth
    ) -> None:
        await auth_client.post(AUTH_SESSION_PATH, json=sign_in_body())
        copied = auth_client.cookies[SESSION_COOKIE_NAME]

        await auth_client.delete(AUTH_SESSION_PATH)

        assert SESSION_COOKIE_NAME not in auth_client.cookies
        assert await web_auth.store.find_session(copied) is None

    async def test_signing_out_through_a_trusted_proxy_ends_the_session_too(
        self, sidebar: AsyncClient, web_auth: WebAuth
    ) -> None:
        """The proxy is let in before its cookie is looked at, as when `hassette login` runs behind one."""
        session_id = await start_session(web_auth)
        sidebar.cookies.set(SESSION_COOKIE_NAME, session_id)

        await sidebar.delete(AUTH_SESSION_PATH)

        assert await web_auth.store.find_session(session_id) is None

    async def test_signing_out_closes_only_that_sessions_connections(
        self, browser: AsyncClient, web_auth: WebAuth
    ) -> None:
        mine = await web_auth.store.find_session(browser.cookies[SESSION_COOKIE_NAME])
        other = await web_auth.store.find_session(await start_session(web_auth))
        assert mine is not None
        assert other is not None
        closed: list[str] = []
        with (
            web_auth.connections.track(mine, lambda: closed.append("mine")),
            web_auth.connections.track(other, lambda: closed.append("other")),
        ):
            await browser.delete(AUTH_SESSION_PATH)

        assert closed == ["mine"]

    async def test_an_api_token_cannot_be_traded_for_a_session(self, auth_client: AsyncClient) -> None:
        response = await auth_client.post(AUTH_SESSION_PATH, json={"token": WEB_API_TEST_TOKEN})

        assert_problem(response, 422, ProblemCode.VALIDATION_FAILED)


class TestGuessLimit:
    """Ten wrong passwords in five minutes pause every password check, and nothing else."""

    async def test_guesses_sent_together_cannot_all_pass(self, auth_client: AsyncClient) -> None:
        responses = await asyncio.gather(
            *(auth_client.post(AUTH_SESSION_PATH, json=sign_in_body("wrong")) for _ in range(WRONG_GUESSES_ALLOWED + 5))
        )

        statuses = [response.status_code for response in responses]
        assert statuses.count(401) == WRONG_GUESSES_ALLOWED
        assert statuses.count(429) == 5

    async def test_pause_blocks_the_right_password_and_says_when_it_ends(
        self, browser: AsyncClient, web_auth: WebAuth
    ) -> None:
        for _ in range(WRONG_GUESSES_ALLOWED - 1):
            await browser.post(AUTH_SESSION_PATH, json=sign_in_body("wrong"))
        # A wrong current password counts too.
        change = {"current_password": "wrong", "new_password": NEW_PASSWORD}
        assert_problem(await browser.put(PASSWORD_PATH, json=change), 401, ProblemCode.INVALID_CREDENTIALS)

        paused = await browser.post(AUTH_SESSION_PATH, json=sign_in_body())

        assert_problem(paused, 429, ProblemCode.SIGN_IN_PAUSED)
        assert 0 < int(paused.headers["Retry-After"]) <= 300
        assert_problem(await browser.put(PASSWORD_PATH, json=change), 429, ProblemCode.SIGN_IN_PAUSED)
        assert (await browser.get(CONFIG_PATH)).status_code == 200, "an open session keeps working"
        assert (await browser.get(CONFIG_PATH, headers=BEARER)).status_code == 200, "so does an API token"

    async def test_a_reset_from_the_command_line_ends_the_pause(
        self, auth_client: AsyncClient, web_auth: WebAuth
    ) -> None:
        for _ in range(WRONG_GUESSES_ALLOWED):
            await auth_client.post(AUTH_SESSION_PATH, json=sign_in_body("wrong"))
        await web_auth.store.reset_password(web_auth.passwords.hasher.hash(NEW_PASSWORD))

        await web_auth.notice_password_reset()

        assert (await auth_client.post(AUTH_SESSION_PATH, json=sign_in_body(NEW_PASSWORD))).status_code == 200


class TestChangePassword:
    async def test_ends_the_other_sessions_and_keeps_this_one_and_the_tokens(
        self, browser: AsyncClient, web_auth: WebAuth
    ) -> None:
        other = await start_session(web_auth)

        response = await browser.put(
            PASSWORD_PATH, json={"current_password": TEST_PASSWORD, "new_password": NEW_PASSWORD}
        )

        assert response.status_code == 200
        assert (await browser.get(CONFIG_PATH)).status_code == 200
        assert await web_auth.store.find_session(other) is None
        assert await web_auth.store.find_token(WEB_API_TEST_TOKEN) is not None
        assert (await browser.post(AUTH_SESSION_PATH, json=sign_in_body())).status_code == 401
        assert (await browser.post(AUTH_SESSION_PATH, json=sign_in_body(NEW_PASSWORD))).status_code == 200

    async def test_closes_only_the_other_sessions_connections(self, browser: AsyncClient, web_auth: WebAuth) -> None:
        mine = await web_auth.store.find_session(browser.cookies[SESSION_COOKIE_NAME])
        other = await web_auth.store.find_session(await start_session(web_auth))
        token = await web_auth.store.find_token(WEB_API_TEST_TOKEN)
        assert mine is not None
        assert other is not None
        assert token is not None
        closed: list[str] = []
        with (
            web_auth.connections.track(mine, lambda: closed.append("mine")),
            web_auth.connections.track(other, lambda: closed.append("other")),
            web_auth.connections.track(token, lambda: closed.append("token")),
        ):
            await browser.put(PASSWORD_PATH, json={"current_password": TEST_PASSWORD, "new_password": NEW_PASSWORD})

        assert closed == ["other"]

    @pytest.mark.parametrize("current", [None, "wrong"])
    async def test_a_browser_needs_the_current_password(self, browser: AsyncClient, current: str | None) -> None:
        response = await browser.put(PASSWORD_PATH, json={"current_password": current, "new_password": NEW_PASSWORD})

        assert_problem(response, 401, ProblemCode.INVALID_CREDENTIALS)

    async def test_a_trusted_proxy_does_not(self, sidebar: AsyncClient) -> None:
        response = await sidebar.put(PASSWORD_PATH, json={"new_password": NEW_PASSWORD})

        assert response.status_code == 200

    async def test_there_must_be_an_account(self, auth_hassette, empty_auth: WebAuth) -> None:
        async with client_for(auth_hassette, empty_auth, trusted=True) as client:
            response = await client.put(PASSWORD_PATH, json={"new_password": NEW_PASSWORD})

        assert_problem(response, 409, ProblemCode.NO_ACCOUNT)

    async def test_a_sign_in_checked_against_the_old_password_gets_no_session(self, web_auth: WebAuth) -> None:
        """A reset landing between the password check and the session's creation must win."""
        account = await web_auth.store.get_account()
        assert account is not None
        await web_auth.store.reset_password("a newer hash")

        assert await web_auth.store.create_session(account.password_hash) is None


class TestAccount:
    async def test_signed_in_browser(self, browser: AsyncClient) -> None:
        assert (await browser.get(ACCOUNT_PATH)).json() == {
            "username": TEST_USERNAME,
            "signed_in": True,
            "current_password_required": True,
        }

    async def test_trusted_proxy(self, sidebar: AsyncClient) -> None:
        assert (await sidebar.get(ACCOUNT_PATH)).json() == {
            "username": TEST_USERNAME,
            "signed_in": False,
            "current_password_required": False,
        }

    async def test_sign_in_turned_off_counts_as_trusted(self, mock_hassette, empty_auth: WebAuth) -> None:
        async with client_for(mock_hassette, empty_auth) as client:
            assert (await client.post(SETUP_PATH, json=sign_in_body())).status_code == 200
            assert (await client.get(ACCOUNT_PATH)).json()["username"] == TEST_USERNAME


class TestTokens:
    async def test_a_new_token_works_and_is_listed_without_its_value(self, browser: AsyncClient) -> None:
        created = (await browser.post(TOKENS_PATH, json={"name": " backup script "})).json()
        listed = await browser.get(TOKENS_PATH)

        assert created["info"]["name"] == "backup script"
        assert created["info"]["last_used_at"] is None
        assert [token["name"] for token in listed.json()] == ["test token", "backup script"]
        assert created["token"] not in listed.text
        used = await browser.get(CONFIG_PATH, headers={"Authorization": f"Bearer {created['token']}"})
        assert used.status_code == 200
        assert (await browser.get(TOKENS_PATH)).json()[1]["last_used_at"] is not None

    async def test_revoking_ends_a_tokens_access(self, browser: AsyncClient) -> None:
        [token] = (await browser.get(TOKENS_PATH)).json()

        assert (await browser.delete(f"{TOKENS_PATH}/{token['id']}")).status_code == 200

        assert (await browser.get(CONFIG_PATH, headers=BEARER)).status_code == 401
        assert_problem(await browser.delete(f"{TOKENS_PATH}/{token['id']}"), 404, ProblemCode.API_TOKEN_NOT_FOUND)

    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [
            ("GET", ACCOUNT_PATH, None),
            ("PUT", PASSWORD_PATH, {"current_password": TEST_PASSWORD, "new_password": NEW_PASSWORD}),
            ("GET", TOKENS_PATH, None),
            ("POST", TOKENS_PATH, {"name": "a spare"}),
            ("DELETE", f"{TOKENS_PATH}/1", None),
            ("POST", REPLACE_PATH, None),
        ],
    )
    async def test_a_token_cannot_manage_the_account(self, auth_client: AsyncClient, method, path, body) -> None:
        """A leaked token that could make another would outlive being revoked."""
        response = await auth_client.request(method, path, json=body, headers=BEARER)

        assert_problem(response, 403, ProblemCode.API_TOKEN_NOT_ALLOWED)

    async def test_a_token_may_revoke_itself(self, auth_client: AsyncClient) -> None:
        assert (await auth_client.delete(CURRENT_TOKEN_PATH, headers=BEARER)).status_code == 200
        assert (await auth_client.get(CONFIG_PATH, headers=BEARER)).status_code == 401

    async def test_a_token_may_revoke_itself_with_sign_in_off(self, mock_hassette, web_auth: WebAuth) -> None:
        """Otherwise it would work again once sign-in is turned back on."""
        async with client_for(mock_hassette, web_auth) as client:
            assert (await client.delete(CURRENT_TOKEN_PATH, headers=BEARER)).status_code == 200
            again = await client.delete(CURRENT_TOKEN_PATH, headers=BEARER)
            assert_problem(again, 401, ProblemCode.NOT_AUTHENTICATED)

        assert await web_auth.store.find_token(WEB_API_TEST_TOKEN) is None

    async def test_an_id_too_large_for_the_database_is_a_client_error(self, browser: AsyncClient) -> None:
        assert_problem(await browser.delete(f"{TOKENS_PATH}/{10**20}"), 422, ProblemCode.VALIDATION_FAILED)

    async def test_a_browser_has_no_current_token(self, browser: AsyncClient) -> None:
        assert_problem(await browser.delete(CURRENT_TOKEN_PATH), 404, ProblemCode.API_TOKEN_NOT_FOUND)


class TestAddonToken:
    """The add-on's token can be replaced but not revoked, until its database is used outside the add-on."""

    @pytest.fixture
    async def addon_token(self, web_auth: WebAuth) -> Credential:
        return Credential("token", (await web_auth.store.create_addon_token("paired")).id)

    async def test_outside_the_addon_it_is_revocable(self, browser: AsyncClient, addon_token: Credential) -> None:
        listed = (await browser.get(TOKENS_PATH)).json()[-1]

        assert (listed["name"], listed["replaceable"]) == (ADDON_TOKEN_NAME, False)
        assert_problem(await browser.post(REPLACE_PATH), 404, ProblemCode.API_TOKEN_NOT_FOUND)
        assert (await browser.delete(f"{TOKENS_PATH}/{addon_token.id}")).status_code == 200

    async def test_in_the_addon_it_is_not(
        self, browser: AsyncClient, web_auth: WebAuth, addon_token: Credential, paired_addon
    ) -> None:
        web_auth.addon = paired_addon(web_auth)

        listed = (await browser.get(TOKENS_PATH)).json()[-1]
        by_browser = await browser.delete(f"{TOKENS_PATH}/{addon_token.id}")
        by_itself = await browser.delete(CURRENT_TOKEN_PATH, headers={"Authorization": "Bearer paired"})

        assert listed["replaceable"] is True
        assert_problem(by_browser, 409, ProblemCode.ADDON_TOKEN_NOT_REVOCABLE)
        assert_problem(by_itself, 409, ProblemCode.ADDON_TOKEN_NOT_REVOCABLE)

    async def test_replace_reports_a_refusal(
        self, browser: AsyncClient, web_auth: WebAuth, addon_token: Credential, paired_addon
    ) -> None:
        """No Supervisor answers at the test's address, so nothing is replaced."""
        web_auth.addon = paired_addon(web_auth)

        assert_problem(await browser.post(REPLACE_PATH), 502, ProblemCode.ADDON_ANNOUNCE_FAILED)
        assert await web_auth.store.still_valid(addon_token)

    @pytest.fixture
    def paired_addon(self, unused_tcp_port: int, tmp_path: Path):
        def build(auth: WebAuth) -> AddonPairing:
            return AddonPairing(
                auth.store,
                auth.connections,
                8126,
                supervisor_url=f"http://127.0.0.1:{unused_tcp_port}",
                legacy_token_file=tmp_path / "missing",
            )

        return build
