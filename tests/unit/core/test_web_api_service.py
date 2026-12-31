"""Unit tests for WebApiService uvicorn configuration, startup guards, and shutdown."""

import asyncio
import contextlib
import ipaddress
import logging
import socket
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import uvicorn
from httpx2 import ASGITransport, AsyncClient

from hassette import context as ctx
from hassette.config.web_models import WebApiConfig
from hassette.core.core import Hassette
from hassette.core.scheduler_service import SchedulerService
from hassette.core.web_api_service import WebApiService
from hassette.exceptions import AuthStoreUnavailableError, FatalError
from hassette.task_bucket import install_loop_hooks
from hassette.web.auth.addon import AddonPairing
from hassette.web.auth.store import AUTH_DB_FILENAME, AuthStore, Credential
from hassette.web.auth.trusted_proxies import EMPTY_TRUSTED_PROXY_SET
from tests.conftest import TestConfig as HassetteTestConfig  # aliased so pytest does not collect it
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS, make_addrinfo, patch_loop_getaddrinfo

_created_services: list[WebApiService] = []
"""Every service the running test built; ``stop_created_services`` winds them down."""


@pytest.fixture(autouse=True)
async def stop_created_services() -> AsyncIterator[None]:
    """End the background work and close the account database that ``on_initialize()`` starts and opens."""
    yield
    while _created_services:
        service = _created_services.pop()
        await service.task_bucket.cancel_all(timeout=HANG_GUARD_TIMEOUT_SECONDS)
        await service.auth.store.close()


def _make_web_api_service(
    unused_tcp_port_factory, tmp_path, *, logging: dict[str, Any] | None = None, **web_api_overrides: Any
) -> WebApiService:
    web_api_config = WebApiConfig(port=unused_tcp_port_factory(), **web_api_overrides)
    logging_kwargs: dict[str, Any] = {} if logging is None else {"logging": logging}
    config = HassetteTestConfig(web_api=web_api_config, data_dir=tmp_path, **logging_kwargs)
    hassette = Hassette(config)

    # WebApiService.__init__ creates its Scheduler child (self.add_child(Scheduler)). Patch Scheduler
    # for the duration of construction so on_initialize() doesn't need a running SchedulerService; this
    # isolates WebApiService's own wiring logic from Scheduler's internals, covered by the scheduler suites.
    with patch("hassette.core.web_api_service.Scheduler") as mock_scheduler_cls:
        mock_scheduler_cls.return_value.run_every = MagicMock()
        service = WebApiService(hassette)
    _created_services.append(service)
    # A sync fixture has no running loop, and its tests start no background work.
    with contextlib.suppress(RuntimeError):
        hassette._loop = asyncio.get_running_loop()
        hassette._loop_thread_id = threading.get_ident()
    return service


@pytest.fixture
def web_api_service(unused_tcp_port_factory, tmp_path) -> WebApiService:
    return _make_web_api_service(unused_tcp_port_factory, tmp_path)


@contextmanager
def patch_uvicorn_serve() -> Iterator[tuple[MagicMock, MagicMock]]:
    """Patch hassette.core.web_api_service.uvicorn so serve() runs against a fake Server
    instance, without binding a real socket. Yields (mock_uvicorn, mock_server).
    """
    mock_server = MagicMock()
    mock_server.serve = AsyncMock()
    with (
        patch("hassette.core.web_api_service.uvicorn") as mock_uvicorn,
        patch("hassette.core.web_api_service._ShieldedStartupServer", return_value=mock_server),
    ):
        yield mock_uvicorn, mock_server


@dataclass(frozen=True)
class StartupGate:
    """Events controlling a gated uvicorn startup."""

    entered: asyncio.Event
    release: asyncio.Event


@contextmanager
def gated_uvicorn_startup() -> Iterator[StartupGate]:
    """Hold uvicorn's real startup until the yielded gate is released."""
    real_startup = uvicorn.Server.startup
    gate = StartupGate(entered=asyncio.Event(), release=asyncio.Event())

    async def gated_startup(server: uvicorn.Server, sockets: list[socket.socket] | None = None) -> None:
        gate.entered.set()
        await gate.release.wait()
        await real_startup(server, sockets=sockets)

    with patch.object(uvicorn.Server, "startup", gated_startup):
        yield gate


async def cancel_serve_during_startup(service: WebApiService, gate: StartupGate) -> asyncio.Task[None]:
    """Start serve(), wait until it reaches the gated startup, and cancel it."""
    serve_task = asyncio.create_task(service.serve())
    await gate.entered.wait()
    serve_task.cancel()
    await asyncio.sleep(0)
    return serve_task


async def finish_startup_and_assert_port_released(
    service: WebApiService, serve_task: asyncio.Task[None], gate: StartupGate
) -> None:
    """Let the gated startup bind, then assert the cancel propagates and the port is closed."""
    gate.release.set()
    with pytest.raises(asyncio.CancelledError):
        await serve_task
    assert not port_is_bound(service.port)


def port_is_bound(port: int) -> bool:
    """Return whether anything holds 127.0.0.1:port, probing with a bind so no connection is accepted."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return True
    return False


class TestUvicornConfig:
    async def test_uses_websockets_sansio_protocol(self, web_api_service: WebApiService) -> None:
        with patch_uvicorn_serve() as (mock_uvicorn, _mock_server):
            await web_api_service.serve()

        config_call = mock_uvicorn.Config.call_args
        assert config_call.kwargs["ws"] == "websockets-sansio"

    async def test_disables_uvicorn_proxy_headers(self, web_api_service: WebApiService) -> None:
        """proxy_headers=False so uvicorn's own ProxyHeadersMiddleware never rewrites
        scope["client"] before trusted_proxies' peer check sees the real peer.
        """
        with patch_uvicorn_serve() as (mock_uvicorn, _mock_server):
            await web_api_service.serve()

        config_call = mock_uvicorn.Config.call_args
        assert config_call.kwargs["proxy_headers"] is False

    @pytest.mark.parametrize(("level", "expected"), [("INFO", False), ("DEBUG", True)])
    async def test_access_log_enabled_only_at_debug(
        self, unused_tcp_port_factory, tmp_path, level: str, expected: bool
    ) -> None:
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, logging={"web_api": level})
        with patch_uvicorn_serve() as (mock_uvicorn, _mock_server):
            await service.serve()

        config_call = mock_uvicorn.Config.call_args
        assert config_call.kwargs["access_log"] is expected

    async def test_serve_passes_auth_state_to_app_factory(self, unused_tcp_port_factory, tmp_path) -> None:
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1")

        await service.on_initialize()

        with (
            patch("hassette.core.web_api_service.create_fastapi_app") as mock_create_app,
            patch_uvicorn_serve(),
        ):
            await service.serve()

        mock_create_app.assert_called_once_with(
            service.hassette,
            auth=service.auth,
            trusted_proxies=service._trusted_proxies,
        )


class TestShutdownSocketCleanup:
    async def test_cancellation_calls_server_shutdown(self, web_api_service: WebApiService) -> None:
        with patch_uvicorn_serve() as (_mock_uvicorn, mock_server):
            mock_server.serve = AsyncMock(side_effect=asyncio.CancelledError)
            mock_server.shutdown = AsyncMock()

            with pytest.raises(asyncio.CancelledError):
                await web_api_service.serve()

            mock_server.shutdown.assert_awaited_once()


class TestCancelDuringStartup:
    @pytest.fixture
    def service(self, unused_tcp_port_factory, tmp_path) -> WebApiService:
        return _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1")

    async def test_cancel_during_create_server_final_tick_releases_port(self, service: WebApiService) -> None:
        """A cancel landing on the tick where create_server is listening but hasn't returned closes the listener.

        Steps the loop one tick at a time: create_server yields once right after it starts
        listening, so a polling helper that sleeps would step past that window.
        """
        serve_task = asyncio.create_task(service.serve())
        for _ in range(100):  # a numeric host needs no resolver thread, so this takes a handful of ticks
            if port_is_bound(service.port):
                break
            await asyncio.sleep(0)
        else:
            pytest.fail("serve() never started listening")
        serve_task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await serve_task

        assert not port_is_bound(service.port)

    async def test_repeated_cancel_during_startup_waits_for_startup_and_releases_port(
        self, service: WebApiService
    ) -> None:
        """A second cancel must not end serve() while startup can still bind with nobody left to close it."""
        with gated_uvicorn_startup() as gate:
            serve_task = await cancel_serve_during_startup(service, gate)

            serve_task.cancel()
            await asyncio.sleep(0)
            assert not serve_task.done(), "serve() ended while startup was still in progress"

            await finish_startup_and_assert_port_released(service, serve_task, gate)

    async def test_startup_outlasting_shutdown_hooks_still_releases_port(self, service: WebApiService) -> None:
        """Startup can finish after on_shutdown cleared the service's server reference; the port is still released."""
        with gated_uvicorn_startup() as gate:
            serve_task = await cancel_serve_during_startup(service, gate)

            await service.on_shutdown()

            await finish_startup_and_assert_port_released(service, serve_task, gate)

    async def test_bucket_cancel_ends_a_hung_startup(self, service: WebApiService) -> None:
        """The startup task joins the service's bucket, so the bucket's cancel stage ends a hung startup."""
        install_loop_hooks(asyncio.get_running_loop())
        with gated_uvicorn_startup() as gate:
            # serve() runs in its service's bucket context in production (the serve wrapper spawns it there)
            with ctx.use_task_bucket(service.task_bucket):
                serve_task = await cancel_serve_during_startup(service, gate)
            assert not serve_task.done()

            pending = await service.task_bucket.cancel_all(timeout=HANG_GUARD_TIMEOUT_SECONDS)

        assert pending == ()
        assert serve_task.cancelled()
        assert not port_is_bound(service.port)


class TestBindFailure:
    async def test_port_in_use_raises_fatal_error_naming_the_port(self, unused_tcp_port_factory, tmp_path) -> None:
        """Uvicorn's sys.exit(1) on a bind failure must surface as a FatalError, not a SystemExit."""
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
            holder.bind(("127.0.0.1", service.port))
            holder.listen()

            with pytest.raises(FatalError, match=f"127.0.0.1:{service.port}"):
                await service.serve()


class TestServerFailure:
    async def test_failure_propagates_without_being_logged_here(
        self, web_api_service: WebApiService, caplog: pytest.LogCaptureFixture
    ) -> None:
        """The serve wrapper reports what leaves serve(), so an ERROR logged here would be a duplicate."""
        with patch_uvicorn_serve() as (_mock_uvicorn, mock_server):
            mock_server.serve = AsyncMock(side_effect=RuntimeError("crash"))

            with caplog.at_level(logging.ERROR), pytest.raises(RuntimeError, match="crash"):
                await web_api_service.serve()

        # Only the service's own records: a checkout with no frontend build also logs that the web UI is missing.
        assert [record for record in caplog.records if record.name == web_api_service.logger.name] == []


async def collect_log_messages(service: WebApiService) -> dict[str, list[str]]:
    """Run on_initialize() with service.logger patched and return the text of every
    info- and warning-level log call, keyed by level name.
    """
    with patch.object(service, "logger") as mock_logger:
        await service.on_initialize()

    return {
        "info": [call.args[0] for call in mock_logger.info.call_args_list],
        "warning": [call.args[0] for call in mock_logger.warning.call_args_list],
    }


class TestStartupGuards:
    """Hard-block guard (auth disabled + non-loopback host) and the informational TLS note (no
    trusted_proxies + non-loopback host).
    """

    async def test_auth_disabled_non_loopback_host_raises(self, unused_tcp_port_factory, tmp_path) -> None:
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, auth_enabled=False, host="0.0.0.0")

        with pytest.raises(FatalError) as exc_info:
            await service.on_initialize()

        message = str(exc_info.value)
        assert "auth_enabled" in message
        assert "host" in message

    @pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
    async def test_auth_disabled_loopback_host_does_not_raise(
        self, unused_tcp_port_factory, tmp_path, host: str
    ) -> None:
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, auth_enabled=False, host=host)

        await service.on_initialize()  # must not raise

    async def test_default_bind_logs_tls_note_at_info_without_warning(self, unused_tcp_port_factory, tmp_path) -> None:
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="0.0.0.0", trusted_proxies=())

        messages = await collect_log_messages(service)

        assert any("TLS" in msg for msg in messages["info"])
        assert messages["warning"] == []

    async def test_no_tls_note_when_trusted_proxies_configured(self, unused_tcp_port_factory, tmp_path) -> None:
        service = _make_web_api_service(
            unused_tcp_port_factory, tmp_path, host="0.0.0.0", trusted_proxies=("10.0.0.5",)
        )

        messages = await collect_log_messages(service)

        assert not any("TLS" in msg for msg in messages["info"] + messages["warning"])

    async def test_no_tls_note_when_host_is_loopback(self, unused_tcp_port_factory, tmp_path) -> None:
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="localhost", trusted_proxies=())

        messages = await collect_log_messages(service)

        assert not any("TLS" in msg for msg in messages["info"] + messages["warning"])


class TestTrustedProxyRefreshScheduling:
    """trusted_proxies hostname entries resolve at startup and periodically thereafter."""

    async def test_schedules_periodic_refresh_job(self, unused_tcp_port_factory, tmp_path) -> None:
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1")

        await service.on_initialize()

        mock_scheduler = cast("MagicMock", service.scheduler)
        mock_scheduler.run_every.assert_called_once()
        call = mock_scheduler.run_every.call_args
        assert call.args[0] == service._refresh_trusted_proxies
        assert call.kwargs["name"] == "web_api_trusted_proxy_refresh"
        assert call.kwargs["if_exists"] == "skip"
        assert call.kwargs["mode"] == "single"

    async def test_resolves_trusted_proxies_at_startup(self, unused_tcp_port_factory, tmp_path) -> None:
        service = _make_web_api_service(
            unused_tcp_port_factory, tmp_path, host="127.0.0.1", trusted_proxies=("10.0.0.5",)
        )

        await service.on_initialize()

        assert service._trusted_proxies is not EMPTY_TRUSTED_PROXY_SET
        addr = ipaddress.ip_address("10.0.0.5")
        assert any(addr in network for network in service._trusted_proxies.all_networks())

    async def test_unresolvable_hostname_still_initializes_and_schedules_refresh(
        self, unused_tcp_port_factory, tmp_path
    ) -> None:
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1", trusted_proxies=("caddy",))

        with patch_loop_getaddrinfo(side_effect=socket.gaierror("Name or service not known")):
            await service.on_initialize()

        assert service.is_ready()
        assert service._trusted_proxies.hostname_entries["caddy"] == frozenset()
        cast("MagicMock", service.scheduler).run_every.assert_called_once()

    async def test_reinitialize_during_dns_outage_keeps_previous_resolution(
        self, unused_tcp_port_factory, tmp_path
    ) -> None:
        """A second on_initialize() must not discard the last-known-good resolution."""
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1", trusted_proxies=("caddy",))
        with patch_loop_getaddrinfo(return_value=[make_addrinfo("172.30.32.2")]):
            await service.on_initialize()

        with patch_loop_getaddrinfo(side_effect=socket.gaierror("temporary failure")):
            await service.on_initialize()

        assert ipaddress.ip_network("172.30.32.2/32") in service._trusted_proxies.all_networks()

    async def test_refresh_job_calls_refresh_trusted_proxies(self, unused_tcp_port_factory, tmp_path) -> None:
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1")

        await service.on_initialize()

        previous = service._trusted_proxies
        with patch("hassette.core.web_api_service.refresh_trusted_proxies") as mock_refresh:
            mock_refresh.return_value = "sentinel-refreshed"
            await service._refresh_trusted_proxies()

        mock_refresh.assert_called_once_with(previous)
        assert service._trusted_proxies == "sentinel-refreshed"


class TestAccountDatabase:
    async def test_prints_a_setup_code_only_while_there_is_no_account(
        self, unused_tcp_port_factory, tmp_path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
    ) -> None:
        """The code goes only to stdout: a token holder can read the stored logs, and could claim the account."""
        first = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1")
        await first.on_initialize()
        assert first.auth.setup_code is not None
        assert first.auth.setup_code in capsys.readouterr().out
        assert first.auth.setup_code not in caplog.text
        await first.auth.store.create_account("jess", "hash")
        await first.auth.store.close()

        second = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1")
        await second.on_initialize()
        await second.auth.store.close()

        assert second.auth.setup_code is None
        assert "setup code" not in capsys.readouterr().out

    async def test_auth_disabled_opens_the_database_and_nothing_else(
        self, unused_tcp_port_factory, tmp_path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The Account page works with sign-in off, but no code is needed and no proxy is consulted."""
        service = _make_web_api_service(
            unused_tcp_port_factory, tmp_path, host="127.0.0.1", auth_enabled=False, trusted_proxies=("10.0.0.5",)
        )

        await service.on_initialize()

        assert not await service.auth.account_exists()
        assert service.auth.setup_code is None
        assert "setup code" not in capsys.readouterr().out
        assert service._trusted_proxies is EMPTY_TRUSTED_PROXY_SET
        cast("MagicMock", service.scheduler).run_every.assert_not_called()

    async def test_an_unusable_database_is_logged_and_startup_goes_on(
        self, unused_tcp_port_factory, tmp_path, caplog: pytest.LogCaptureFixture
    ) -> None:
        path = tmp_path / AUTH_DB_FILENAME
        path.write_bytes(b"garbage" * 200)
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1")

        await service.on_initialize()

        assert service.is_ready()
        [error] = [record for record in caplog.records if record.levelno == logging.ERROR]
        assert str(path) in error.getMessage()
        assert service.auth.setup_code is None

    async def test_a_failure_after_opening_closes_the_database(
        self, unused_tcp_port_factory, tmp_path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """An open one without the add-on's token would answer a paired integration with a 401, and it would stop."""
        monkeypatch.setenv("HASSETTE_DOCKER_RUNTIME", "addon")
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1")

        with patch.object(AddonPairing, "prepare_token", side_effect=AuthStoreUnavailableError("disk full")):
            await service.on_initialize()

        with pytest.raises(AuthStoreUnavailableError):
            await service.auth.store.find_token("the integration's token")
        assert service.auth.addon is None
        assert "disk full" in caplog.text

    async def test_a_reset_from_another_process_is_noticed(
        self, unused_tcp_port_factory, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("hassette.core.web_api_service.PASSWORD_RESET_POLL_SECONDS", 0.01)
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1")
        await service.on_initialize()
        await service.auth.store.create_account("jess", "old")
        closed = asyncio.Event()

        with service.auth.connections.track(Credential("session", 1), closed.set):
            command = AuthStore(tmp_path / AUTH_DB_FILENAME)
            await command.open()
            await command.reset_password("new")
            await command.close()
            await asyncio.wait_for(closed.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    async def test_the_addon_is_announced_once_it_serves(
        self, unused_tcp_port_factory, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HASSETTE_DOCKER_RUNTIME", "addon")
        monkeypatch.setattr("hassette.web.auth.addon.LEGACY_TOKEN_FILE", tmp_path / "missing")
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1")
        await service.on_initialize()
        assert service.auth.addon is not None
        announced = asyncio.Event()

        async def announce() -> None:
            assert port_is_bound(service.port)
            announced.set()

        with patch.object(service.auth.addon, "announce_current", side_effect=announce):
            serve_task = asyncio.create_task(service.serve())
            await asyncio.wait_for(announced.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
            serve_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await serve_task


class TestSchedulerServiceDependency:
    def test_depends_on_includes_scheduler_service(self) -> None:
        assert SchedulerService in WebApiService.depends_on


class TestSchedulerChildLifecycle:
    """Regression coverage for the Scheduler child being created exactly once, in __init__,
    rather than on every on_initialize() call.

    A same-instance shutdown() + initialize() runs on_initialize() again without re-construction.
    Resource children are only ever reset in __init__ — nothing evicts an entry on shutdown — so if
    add_child(Scheduler) ran inside on_initialize() instead, each re-initialization would append a new
    Scheduler child without removing the stale, already-shut-down one.
    """

    def test_scheduler_child_created_once_in_init(self, unused_tcp_port_factory, tmp_path) -> None:
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1")

        assert service.scheduler in service.children
        assert sum(1 for child in service.children if child is service.scheduler) == 1

    async def test_second_initialize_does_not_accumulate_scheduler_children(
        self, unused_tcp_port_factory, tmp_path
    ) -> None:
        service = _make_web_api_service(unused_tcp_port_factory, tmp_path, host="127.0.0.1")
        first_scheduler = service.scheduler
        children_after_construction = list(service.children)

        await service.on_initialize()
        await service.on_initialize()  # simulate a second initialize() on the same instance

        assert service.scheduler is first_scheduler
        assert service.children == children_after_construction


class TestLiveAppTrustedProxyRefresh:
    """Regression coverage for a periodic refresh tick reaching the *already-serving* FastAPI
    app, not just ``WebApiService``'s own ``_trusted_proxies`` attribute.

    ``serve()`` builds the FastAPI app exactly once via ``create_fastapi_app()``, which copies
    the resolved trusted-proxy set onto ``app.state.trusted_proxies`` as a single reference.
    Before this fix, ``_refresh_trusted_proxies()`` only rebound the service's own attribute —
    nothing downstream re-read it, so the periodic ``Scheduler.run_every()`` job silently updated
    a value the live, already-serving app never saw again. A unit test of
    ``refresh_trusted_proxies()`` alone (or one that builds a brand-new ``create_fastapi_app()``
    with the refreshed value) can't catch this — it has to exercise a live app that was already
    built by ``serve()`` before the refresh tick fires.
    """

    async def test_refresh_after_serve_updates_live_app_trusted_proxies(
        self, unused_tcp_port_factory, tmp_path
    ) -> None:
        service = _make_web_api_service(
            unused_tcp_port_factory, tmp_path, host="127.0.0.1", trusted_proxies=("proxy.internal",)
        )

        with patch_loop_getaddrinfo(return_value=[make_addrinfo("172.30.32.2")]):
            await service.on_initialize()

        # Simulate serve() building the live FastAPI app, without actually binding a socket.
        with patch_uvicorn_serve():
            await service.serve()

        assert service._app is not None
        live_app = service._app

        # Before the refresh tick: the original resolved address is trusted.
        transport = ASGITransport(app=live_app, client=("172.30.32.2", 12345))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/api/config")
        assert resp.status_code == 200

        # Periodic refresh tick: the sibling proxy container was recreated with a new IP (same
        # hostname) -- exactly as Scheduler.run_every() would observe on its next run.
        with patch_loop_getaddrinfo(return_value=[make_addrinfo("172.30.32.9")]):
            await service._refresh_trusted_proxies()

        # The refresh must be visible on the SAME already-serving app instance -- no rebuild.
        assert service._app is live_app

        new_transport = ASGITransport(app=live_app, client=("172.30.32.9", 12345))
        async with AsyncClient(transport=new_transport, base_url="http://test") as client:
            new_resp = await client.get("/api/config")
        assert new_resp.status_code == 200

        old_transport = ASGITransport(app=live_app, client=("172.30.32.2", 12345))
        async with AsyncClient(transport=old_transport, base_url="http://test") as client:
            old_resp = await client.get("/api/config")
        assert old_resp.status_code == 401
