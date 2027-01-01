"""Unit tests for ``AuthStore``: the file it keeps, and what it does with one it can't use (spec 193)."""

import asyncio
import os
import sqlite3
import stat
from pathlib import Path

import pytest

from hassette.exceptions.storage import AuthStoreUnavailableError
from hassette.web.auth.store import (
    AUTH_DB_FILENAME,
    AUTH_FILE_FORMAT,
    LAST_USED_SAVE_SECONDS,
    AuthStore,
    Credential,
    hash_secret,
)
from tests.support.web_auth import patch_now


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "data" / AUTH_DB_FILENAME


@pytest.fixture
async def store(path: Path):
    opened = AuthStore(path)
    await opened.open()
    yield opened
    await opened.close()


def mode_of(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def dump(path: Path) -> str:
    """Everything stored, as text."""
    conn = sqlite3.connect(path)
    try:
        return "\n".join(conn.iterdump())
    finally:
        conn.close()


class TestFile:
    async def test_only_its_owner_can_read_it(self, store: AuthStore, path: Path) -> None:
        await store.create_account("jess", "hash")

        for suffix in ("", "-wal", "-shm"):
            assert mode_of(Path(f"{path}{suffix}")) == 0o600, suffix

    async def test_opening_tightens_a_restored_copy(self, path: Path) -> None:
        """Restoring a snapshot makes a new file with the default mode."""
        first = AuthStore(path)
        await first.open()
        await first.close()
        path.chmod(0o644)  # noqa: ASYNC240

        second = AuthStore(path)
        await second.open()
        try:
            assert mode_of(path) == 0o600
        finally:
            await second.close()

    async def test_secrets_are_stored_only_as_hashes(self, store: AuthStore, path: Path) -> None:
        await store.create_account("jess", "password hash")
        session = await store.create_session("password hash")
        token, _ = await store.create_token("script")
        await store.create_addon_token("addon secret")

        stored = dump(path)

        assert session is not None
        assert session not in stored
        assert token not in stored
        assert hash_secret(token) in stored
        assert "addon secret" in stored, "the one kept readable, to announce again"

    async def test_state_survives_reopening(self, path: Path) -> None:
        first = AuthStore(path)
        await first.open()
        await first.create_account("jess", "hash")
        token, _ = await first.create_token("script")
        await first.close()

        second = AuthStore(path)
        await second.open()
        try:
            account = await second.get_account()
            assert account is not None
            assert account.username == "jess"
            assert await second.find_token(token) is not None
        finally:
            await second.close()


class TestUnusableFile:
    async def test_a_corrupt_file_is_refused_and_kept(self, path: Path) -> None:
        path.parent.mkdir()
        path.write_bytes(b"not a database" * 100)  # noqa: ASYNC240
        store = AuthStore(path)

        with pytest.raises(AuthStoreUnavailableError, match="corrupt") as exc_info:
            await store.open()

        assert str(path) in str(exc_info.value)
        assert "delete it with its -wal and -shm files" in str(exc_info.value)
        assert path.read_bytes() == b"not a database" * 100  # noqa: ASYNC240
        with pytest.raises(AuthStoreUnavailableError):
            await store.get_account()

    async def test_a_newer_file_is_refused(self, path: Path) -> None:
        path.parent.mkdir()
        conn = sqlite3.connect(path)
        conn.execute(f"PRAGMA user_version = {AUTH_FILE_FORMAT.supported_version + 1}")
        conn.close()

        with pytest.raises(AuthStoreUnavailableError, match="written by a newer Hassette"):
            await AuthStore(path).open()

    @pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
    async def test_a_folder_that_cannot_be_written_is_refused(self, path: Path) -> None:
        path.parent.mkdir(mode=0o500)

        with pytest.raises(AuthStoreUnavailableError, match="user owns the file"):
            await AuthStore(path).open()

    async def test_a_failing_statement_is_an_unavailable_store(
        self, store: AuthStore, path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        conn = sqlite3.connect(path)
        conn.execute("DROP TABLE sessions")
        conn.close()

        with pytest.raises(AuthStoreUnavailableError):
            await store.find_session("anything")

        assert str(path) in caplog.text


class TestWrites:
    async def test_there_is_only_ever_one_account(self, store: AuthStore) -> None:
        results = await asyncio.gather(*(store.create_account(name, "hash") for name in ("a", "b", "c")))

        assert sorted(results) == [False, False, True]

    async def test_a_cancelled_caller_does_not_stop_the_write(self, store: AuthStore) -> None:
        entered = asyncio.Event()
        release = asyncio.Event()

        async def job(conn) -> None:
            await conn.execute("INSERT INTO account VALUES (1, 'jess', 'hash', 0, 0)")
            entered.set()
            await release.wait()

        task = asyncio.create_task(store.write(job))
        await asyncio.wait_for(entered.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()

        assert await store.create_account("other", "hash") is False, "the first write finished"

    async def test_a_failed_job_leaves_nothing_behind(self, store: AuthStore) -> None:
        async def job(conn) -> None:
            await conn.execute("INSERT INTO account VALUES (1, 'jess', 'hash', 0, 0)")
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            await store.write(job)

        assert await store.get_account() is None
        assert await store.create_account("jess", "hash"), "the connection still takes writes"

    async def test_a_reset_ends_every_session_and_raises_the_count(self, store: AuthStore) -> None:
        assert await store.reset_password("new") is False, "no account to reset"
        await store.create_account("jess", "old")
        session = await store.create_session("old")
        assert session is not None

        assert await store.reset_password("new")

        account = await store.get_account()
        assert account is not None
        assert (account.password_hash, account.reset_count) == ("new", 1)
        assert await store.find_session(session) is None


class TestLastUsed:
    async def test_saved_at_most_once_an_hour(self, store: AuthStore) -> None:
        _, token = await store.create_token("script")
        credential = Credential("token", token.id)

        assert await store.save_last_used(credential), "the first use"
        assert not await store.save_last_used(credential)
        with patch_now(offset=LAST_USED_SAVE_SECONDS):
            assert await store.save_last_used(credential)

    async def test_a_failure_is_logged_not_raised(self, store: AuthStore, caplog: pytest.LogCaptureFixture) -> None:
        await store.close()

        assert await store.save_last_used(Credential("token", 1)) is False
        assert "Couldn't save when a token was last used" in caplog.text
