"""WebApiService: runs the FastAPI/uvicorn server."""

import asyncio
import socket
import typing
from contextlib import suppress
from typing import ClassVar

import uvicorn
from fastapi import FastAPI
from hassette_wire import LogLevel

from hassette.config.helpers import is_addon_runtime
from hassette.core.database.queries.query_service import DatabaseQueryService
from hassette.core.runtime_query_service import RuntimeQueryService
from hassette.core.scheduler_service import SchedulerService
from hassette.exceptions import FatalError
from hassette.exceptions.storage import AuthStoreUnavailableError
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready
from hassette.resources.service import Service
from hassette.scheduler import Scheduler
from hassette.utils.net_utils import format_host, is_loopback_host
from hassette.web.app import create_fastapi_app
from hassette.web.auth.addon import AddonPairing
from hassette.web.auth.service import WebAuth
from hassette.web.auth.store import AUTH_DB_FILENAME, AuthStore
from hassette.web.auth.trusted_proxies import (
    EMPTY_TRUSTED_PROXY_SET,
    TrustedProxySet,
    refresh_trusted_proxies,
    resolve_trusted_proxies,
)

if typing.TYPE_CHECKING:
    from hassette import Hassette

_GRACEFUL_SHUTDOWN_TIMEOUT = 3

_TRUSTED_PROXY_REFRESH_INTERVAL_MINUTES = 5
"""How often trusted_proxies hostname entries are re-resolved via DNS."""

_TRUSTED_PROXY_REFRESH_JOB_NAME = "web_api_trusted_proxy_refresh"

PASSWORD_RESET_POLL_SECONDS = 3
"""How often the account database is checked for a password reset from the command line."""


class _ShieldedStartupServer(uvicorn.Server):
    """A uvicorn server whose startup runs to completion even if the serving task is cancelled.

    ``loop.create_server()`` starts listening and then yields once before returning. A cancel on
    that tick would leave ``servers`` unassigned and ``started`` False, with nothing able to close
    the listener. Finishing startup first lets the caller's cancel path shut the server down.

    The startup task joins the service's task bucket, so the bucket's shutdown stage cancels it past
    the shield. That is what bounds a startup that never returns. One gap is accepted: if startup
    outlasts the serve task's shutdown bound and that cancel lands just as startup binds, the listener
    stays open until the process exits.
    """

    serving: asyncio.Event
    """Set once the server is listening."""

    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.serving = asyncio.Event()

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        """Run uvicorn's startup in a shielded task, waiting for it to finish before re-raising a cancel.

        Raises:
            SystemExit: If uvicorn cannot bind and the caller was not cancelled.
        """
        startup = super().startup

        async def run() -> SystemExit | None:
            try:
                await startup(sockets=sockets)
            except SystemExit as exc:
                return exc  # a SystemExit escaping a task would stop the event loop; re-raised below
            self.serving.set()
            return None

        task = asyncio.create_task(run())
        try:
            exit_exc = await asyncio.shield(task)
        except asyncio.CancelledError:
            # Startup must finish so the caller can see `started` and shut down, however many cancels arrive.
            while not task.done():
                with suppress(asyncio.CancelledError):
                    await asyncio.wait({task})
            raise
        if exit_exc is not None:
            raise exit_exc


class WebApiService(Service):
    """Runs the FastAPI/uvicorn server for the web API and healthcheck."""

    depends_on: ClassVar[list[type[Resource]]] = [RuntimeQueryService, DatabaseQueryService, SchedulerService]
    required: ClassVar[bool] = True

    host: str
    port: int
    scheduler: Scheduler
    _server: uvicorn.Server | None
    _app: FastAPI | None
    auth: WebAuth
    """The account, sessions and API tokens. Its store stays closed when the file can't be used."""
    _trusted_proxies: TrustedProxySet
    _password_reset_watch: asyncio.Task[None] | None

    def __init__(self, hassette: "Hassette", *, parent: "Resource | None" = None) -> None:
        super().__init__(hassette, parent=parent)
        self.host = hassette.config.web_api.host
        self.port = hassette.config.web_api.port
        self._server = None
        self._app = None
        self.auth = WebAuth(AuthStore(hassette.config.data_dir / AUTH_DB_FILENAME))
        self._trusted_proxies = EMPTY_TRUSTED_PROXY_SET
        self._password_reset_watch = None
        self.scheduler = self.add_child(Scheduler)

    @property
    def config_log_level(self) -> LogLevel:
        """Return the ``logging.web_api`` level, also passed to uvicorn as its log level."""
        return self.hassette.config.logging.web_api

    async def on_initialize(self) -> None:
        """Validate the bind/auth combination and prepare auth state before serving.

        Opens the account database whether or not auth is enabled, so the account can be set up before turning it
        on. When auth is enabled, also resolves the trusted proxies, schedules their periodic refresh, and prints the
        setup code if there's no account yet.

        Raises:
            FatalError: If auth is disabled while binding to a non-loopback host.
        """
        web_api_config = self.hassette.config.web_api
        is_loopback = is_loopback_host(web_api_config.host)

        # Hard block: an explicitly-disabled auth on a non-loopback bind would serve an
        # unauthenticated API to any network peer that can reach the port.
        if not web_api_config.auth_enabled and not is_loopback:
            raise FatalError(
                f"Cannot start Web API with auth_enabled=False and host={web_api_config.host!r}. "
                "Disabling auth_enabled requires host to be a loopback address (127.0.0.1, ::1, or "
                "localhost) — otherwise the API would be unauthenticated for any network peer that "
                "can reach the port. Set auth_enabled=True, or bind host to a loopback address."
            )

        # Informational only: this is the default deployment (all interfaces, plain HTTP, like
        # Home Assistant's own default), so it must not warn. Auth still protects
        # the API — the note is about transport security, not authentication.
        if not is_loopback and not web_api_config.trusted_proxies:
            self.logger.info(
                "Web API is serving plain HTTP on non-loopback host %r. "
                "For remote access, put a TLS-terminating reverse proxy in front of it.",
                web_api_config.host,
            )

        await self.start_auth()

        # Neither half of the gate consults trusted_proxies when auth is disabled, so resolving them here would be pure
        # overhead, and could even fail startup (TrustedProxyConfigError) for machinery this run never uses.
        if web_api_config.auth_enabled:
            # Passing the current set carries last-known-good hostname resolutions into a new
            # initialization; a hostname that doesn't resolve never fails startup.
            self._trusted_proxies = await resolve_trusted_proxies(
                web_api_config.trusted_proxies, previous=self._trusted_proxies
            )
            self.scheduler.run_every(
                self._refresh_trusted_proxies,
                minutes=_TRUSTED_PROXY_REFRESH_INTERVAL_MINUTES,
                name=_TRUSTED_PROXY_REFRESH_JOB_NAME,
                if_exists="skip",
                mode="single",
            )

        # RuntimeQueryService, DatabaseQueryService, and SchedulerService are guaranteed ready
        # by depends_on auto-wait.
        mark_ready(self, reason="Web API service initialized")

    async def start_auth(self) -> None:
        """Open the account database, prepare the add-on's token, print the setup code, and watch for password resets.

        A database that can't be used stops nothing else: hassette and its apps run, and the web API refuses everyone
        but trusted proxies.
        """
        try:
            await self.auth.store.open()
            if is_addon_runtime():
                self.auth.addon = AddonPairing(self.auth.store, self.auth.connections, self.port)
                await self.auth.addon.prepare_token()
            account = await self.auth.store.get_account()
        except AuthStoreUnavailableError as exc:
            # Closed even if only a later step failed. An open store that lacks the add-on's token would answer
            # the paired integration with a 401, which makes it ask the user for a new token. A closed one
            # answers a 503.
            self.auth.store.force_close()
            self.auth.addon = None
            self.logger.error(
                "%s\n  Until this is fixed and Hassette restarts, nobody can sign in to the web UI and every API token"
                " is refused.",
                exc,
                extra={"path": str(self.auth.store.path)},
            )
            return
        self.auth.seen_reset_count = 0 if account is None else account.reset_count
        if account is None and self.hassette.config.web_api.auth_enabled:
            print_setup_code(
                self.auth.make_setup_code(),
                f"http://{format_host(self.host)}:{self.port}",
                addon_runtime=self.auth.addon is not None,
            )
        if self._password_reset_watch is None or self._password_reset_watch.done():
            self._password_reset_watch = self.task_bucket.spawn(
                self.watch_for_password_reset(), name="web_api:watch_for_password_reset"
            )

    async def watch_for_password_reset(self) -> None:
        """Check for a password reset from the command line every few seconds, until shutdown.

        Not a scheduled job, because each run of one is recorded in the database.
        """
        while True:
            await asyncio.sleep(PASSWORD_RESET_POLL_SECONDS)
            # AuthStore logs the failure; the next check may work.
            with suppress(AuthStoreUnavailableError):
                await self.auth.notice_password_reset()

    async def announce_addon_when_serving(self, server: _ShieldedStartupServer, addon: AddonPairing) -> None:
        """Tell Home Assistant how to reach the add-on once ``server`` answers, so pairing can succeed at once."""
        await server.serving.wait()
        with suppress(AuthStoreUnavailableError):
            await addon.announce_current()

    async def _refresh_trusted_proxies(self) -> None:
        """Periodic job body: re-resolve trusted_proxies hostname entries.

        Scheduled via ``self.scheduler.run_every()`` in ``on_initialize()``. Delegates entirely
        to :func:`hassette.web.auth.trusted_proxies.refresh_trusted_proxies`, which never raises — a hostname
        that fails to re-resolve keeps its last-known-good addresses.

        ``serve()`` builds the FastAPI app once and hands ``self._trusted_proxies`` to
        :func:`hassette.web.app.create_fastapi_app`, which copies it onto ``app.state`` as a
        single reference — rebinding ``self._trusted_proxies`` alone would leave that reference
        stale for the life of the running server. Once ``serve()`` has built ``self._app``, this
        also writes the refreshed set through to ``self._app.state.trusted_proxies`` so a request
        against the already-serving app observes the refresh immediately, not just a future
        initialization.
        """
        refreshed = await refresh_trusted_proxies(self._trusted_proxies)
        self._trusted_proxies = refreshed
        if self._app is not None:
            self._app.state.trusted_proxies = refreshed

    async def serve(self) -> None:
        """Build the FastAPI app and run uvicorn on the configured host and port until shutdown.

        On cancellation, asks a started server to shut down before re-raising.

        Raises:
            FatalError: If uvicorn cannot bind to the configured host and port.
        """
        app = create_fastapi_app(
            self.hassette,
            auth=self.auth,
            trusted_proxies=self._trusted_proxies,
        )
        self._app = app

        config = uvicorn.Config(
            app=app,
            host=self.host,
            port=self.port,
            log_level=self.config_log_level.lower(),
            # One access line per request (health pollers hit every 30s) drowns real events; keep them for DEBUG only.
            access_log=self.config_log_level == "DEBUG",
            lifespan="off",
            # The pyproject floor (uvicorn >= 0.52.1) is what this backend needs for /ws: the ASGI denial-response
            # extension (send_denial_response) that rejects a bad token with a 401, and write flow control that
            # blocks send() while a client's socket is backed up, without which the /ws send deadline never fires.
            ws="websockets-sansio",
            timeout_graceful_shutdown=_GRACEFUL_SHUTDOWN_TIMEOUT,
            # Uvicorn's own ProxyHeadersMiddleware would otherwise silently trust X-Forwarded-For
            # from whatever FORWARDED_ALLOW_IPS resolves to (default "127.0.0.1") and rewrite
            # scope["client"] before trusted_proxies' peer check ever sees the real peer.
            proxy_headers=False,
        )
        # serve() can outlive its shutdown bound while startup finishes, and on_shutdown clears self._server by then.
        server = _ShieldedStartupServer(config)
        self._server = server

        self.logger.info("Web API server starting on %s:%s", self.host, self.port)
        if self.auth.addon is not None:
            self.task_bucket.spawn(
                self.announce_addon_when_serving(server, self.auth.addon), name="web_api:announce_addon"
            )

        try:
            await server.serve()
        except asyncio.CancelledError:
            if server.started:
                server.should_exit = True
                try:
                    await asyncio.shield(server.shutdown())
                except Exception:
                    self.logger.warning("uvicorn shutdown raised during cancellation", exc_info=True)
            raise
        except SystemExit as exc:
            # uvicorn's Server.startup() logs the bind OSError and calls sys.exit(1) when it can't
            # bind host:port — its only sys.exit. Left alone, SystemExit escapes the serve task and
            # ends the process with no teardown. A bind failure is fatal: the usual cause is another
            # instance holding the port, and a bad host/port never self-corrects.
            raise FatalError(
                f"Web API could not bind to {self.host}:{self.port} — is the port already in use "
                "(another hassette instance running?) or the host not a local address?"
            ) from exc

    async def before_shutdown(self) -> None:
        """Set uvicorn's ``should_exit`` flag so the running server begins a graceful stop."""
        if self._server is not None:
            self.logger.debug("Signalling Web API server to shut down")
            self._server.should_exit = True

    async def on_shutdown(self) -> None:
        """Drop the references to the uvicorn server and FastAPI app."""
        if self._server is not None:
            self.logger.debug("Cleaning up Web API server reference")
            self._server = None
        self._app = None

    async def cleanup(self) -> None:
        """Close the account database, after the last request has finished."""
        await super().cleanup()
        await self.auth.store.close()

    def _force_terminal(self) -> None:
        """Also stop the account database's connection."""
        self.auth.store.force_close()
        super()._force_terminal()


def print_setup_code(code: str, url: str, *, addon_runtime: bool) -> None:
    """Print how to create the account.

    Straight to stdout rather than through logging: hassette's stored logs can be read with an API token, whose holder
    could then create the account.
    """
    if addon_runtime:
        steps = [
            "Open Hassette from the Home Assistant sidebar; you don't need to sign in there.",
            "To create an account through a published port instead, use this setup code:",
        ]
    else:
        steps = [f"Open {url} to create the account, and enter this setup code:"]
    lines = ["", "Hassette has no account yet.", *steps, "", f"    {code}", "", "The code changes on each start.", ""]
    print("\n".join(lines), flush=True)
