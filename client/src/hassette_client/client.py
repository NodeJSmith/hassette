"""The typed async client for hassette's HTTP API."""

import math
from collections.abc import Awaitable, Callable, Collection, Sequence
from typing import NoReturn

import aiohttp
from hassette_wire import (
    ActionResponse,
    ActivityFeedEntry,
    AppAction,
    AppConfigResponse,
    AppGridResponse,
    AppHealth,
    AppListResponse,
    AppSource,
    AppSummary,
    BlockingFindingsResponse,
    CalledTarget,
    CallTargetKind,
    ConfigSchemaResponse,
    CounterHistoryResponse,
    DebugCaptureRequest,
    DebugCaptureResponse,
    EntityCommandResponse,
    Execution,
    ExecutionDetailResponse,
    ExecutionKind,
    JobSummary,
    JobTriggerResponse,
    ListenerMiss,
    ListenerMissReason,
    ListenerSummary,
    LivenessResponse,
    LogEntry,
    LogLevel,
    LogLevelRequest,
    LogLevelResponse,
    QueryAuthor,
    QuerySourceTier,
    ReadinessResponse,
    ReloadRequest,
    ReloadResponse,
    SystemStatusResponse,
    TargetCallsResponse,
    TelemetryStatusResponse,
    TimelineEntryType,
    TimelineResponse,
    TimelineShow,
    UnattributedBlockingResponse,
)

from hassette_client import stream
from hassette_client.stream import MessageT
from hassette_client.transport import DEFAULT_REQUEST_TIMEOUT, Transport, path_segment


class HassetteClient:
    """Async client for one hassette server's HTTP API.

    The client uses the ``aiohttp.ClientSession`` it's given and never creates or closes one, so the
    caller owns the session's lifetime, connection pool and TLS settings. Inside Home Assistant, pass
    ``async_get_clientsession(hass)``.

    Every method returns a ``hassette_wire`` model, parsed leniently: unknown fields are ignored, and
    an enum or ``Literal`` value newer than this client arrives as a ``hassette_wire.UnknownValue``.
    Every network or server failure raises a :class:`~hassette_client.errors.HassetteClientError`
    subclass; the client never retries. A list response fails as a whole when any element doesn't
    match its model.

    Telemetry filters are keyword-only and named as the server names them. ``since`` is a Unix
    timestamp; records before it are left out. A filter left as ``None`` isn't sent, so the server
    applies its default.

    Args:
        session: The session to send requests on.
        base_url: The server's root URL, such as ``"http://127.0.0.1:8126"``. A path prefix is kept,
            for a server behind a reverse proxy.
        token: The web API token. With ``None``, requests carry no ``Authorization`` header, which a
            server that trusts the caller's address as a proxy accepts. Any string, including an empty
            one, is sent as a bearer token, so an empty token is rejected rather than falling back to that.
        request_timeout: Seconds allowed for each request, including reading the body. Must be
            positive and finite. For a slow app action, use a second client with a longer timeout on the same
            session.

    Raises:
        ValueError: ``request_timeout`` isn't positive and finite, raised here. A path argument is empty, ``.``
            or ``..``, or contains ``/``, raised before any request.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        *,
        token: str | None = None,
        request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
    ) -> None:
        # aiohttp reads a total of 0 or less, or NaN, as "no timeout", which would leave requests unbounded,
        # and infinity overflows on the first request instead of raising a client error.
        if not (math.isfinite(request_timeout) and request_timeout > 0):
            raise ValueError(f"request_timeout must be a positive finite number, got {request_timeout!r}")
        self._transport = Transport(session, base_url, token=token, request_timeout=request_timeout)

    async def get_health(self) -> SystemStatusResponse:
        """Get the server's status, version, connection state and boot issues.

        Pass the result to :func:`~hassette_client.check_server_version` to check the server is new
        enough for this client. This method itself works against any server version.
        """
        return await self._transport.request("GET", "/api/health", SystemStatusResponse)

    async def get_liveness(self) -> LivenessResponse:
        """Check that the server process is up and answering."""
        return await self._transport.request("GET", "/api/health/live", LivenessResponse)

    async def get_ready(self) -> ReadinessResponse:
        """Check whether the server is ready to serve.

        Returns the readiness model whether the server answers 200 (ready) or 503 (not ready); read
        its fields rather than catching an error.
        """
        return await self._transport.request("GET", "/api/health/ready", ReadinessResponse, status_model_on_503=True)

    async def get_apps(self) -> AppListResponse:
        """List every configured app with its instances and status.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        return await self._transport.request("GET", "/api/apps", AppListResponse)

    async def listen(
        self,
        on_message: Callable[[MessageT], Awaitable[None]],
        *,
        types: Collection[type[MessageT]],
        on_connected: Callable[[], Awaitable[None]] | None = None,
    ) -> NoReturn:
        """Stream the server's ``/api/ws`` messages of the requested types until the connection ends.

        Run it as a background task. It connects with this client's session and token, waits for the server's
        ``connected`` message, awaits ``on_connected()``, then awaits ``on_message`` for each message whose type
        is in ``types``, one at a time and in arrival order. Every other message type, including types newer than
        this client, is skipped without being parsed. It never returns and never reconnects: when the stream ends
        it raises, and the caller decides whether to connect again. Cancelling the task closes the socket.

        A protocol heartbeat every 30 seconds ends a connection that stopped answering within about 45 seconds.
        A callback that blocks for that long can end a healthy stream on older aiohttp releases.

        Args:
            on_message: Called with each requested message, parsed leniently as its ``hassette_wire`` class.
                An exception it raises propagates out of ``listen``.
            types: The ``hassette_wire`` ``WsMessage`` classes to receive, such as
                ``EntityStateChangedWsMessage`` and ``AppStatusChangedWsMessage``.
            on_connected: Called once the stream is receiving, before any message is passed on. Fetch the state
                you track here (``get_apps()`` for entity state) on every connect, including the first: anything
                changed before the stream opened is only in that fetch, and a message received while it runs is
                passed on only after it returns. Apply a pushed ``EntityStateChangedWsMessage`` only when its
                ``boot_id`` equals the applied listing's and its ``entity_revision`` is newer; ignore other boots'
                messages rather than treating them as a restart, since a restart during the fetch can leave old-boot
                messages queued on this socket. Apply an ``AppStatusChangedWsMessage`` only when its
                ``status_revision`` is strictly greater than the app's ``AppSummary.status_revision``, and refetch
                on ``AppsChangedWsMessage``.

        Raises:
            ValueError: A class in ``types`` isn't a ``/ws`` message, or is ``ConnectedWsMessage``.
            AuthenticationError: The server rejected the token. Other error statuses raise the class
                ``HassetteHTTPError`` documents for them.
            ForbiddenError: A hassette server older than the release that added ``listen`` rejected the token with
                a bare 403 instead of a 401; treat it as a rejected token.
            HassetteTimeoutError: Connecting, or the ``connected`` message, took longer than ``request_timeout``.
            HassetteConnectionError: The connection failed, or the stream ended after it opened: the server
                closed it, it stopped answering heartbeats, or it was reset.
            ResponseValidationError: A message of a requested type didn't parse, or a frame wasn't JSON.
        """
        await stream.listen(self._transport, on_message, types, on_connected)

    async def get_app(self, app_key: str) -> AppSummary:
        """Get one app with its instances and status.

        Raises:
            InvalidAppKeyError: ``app_key`` isn't a valid app key.
            AppNotFoundError: No app with this key is configured.
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        return await self._transport.request("GET", app_path(app_key), AppSummary)

    async def action(self, app_key: str, action: AppAction, *, instance: str | None = None) -> ActionResponse:
        """Start, stop or reload an app, or one of its instances.

        The server answers only once the action has finished, including the app's
        ``on_initialize()``, so a slow app can take longer than the client's ``request_timeout``. Use
        a second client with a longer ``request_timeout`` on the same session for those.

        The response lists what the action did to each instance it targeted (``outcomes``). It is
        returned only when every instance succeeded; otherwise the error's ``problem.outcomes`` holds
        the same list.

        After a timeout or connection error the outcome is unknown. Sending ``start`` or ``stop``
        again is safe, since each converges on a state, except on an instance that needs a hassette
        restart, which answers ``NeedsRestartError`` until hassette restarts. Sending ``reload`` again
        reloads the app a second time, so check the app's status first. The server never refuses an action for being
        busy: it waits for whatever apps are starting or stopping, then runs. It still runs when this client has
        given up on it.

        Args:
            app_key: The app to act on.
            action: ``"start"``, ``"stop"`` or ``"reload"``. Not checked locally: an action the server
                doesn't know raises the server's ``NotFoundError``.
            instance: An instance name, to act on that instance alone. ``None`` acts on every instance.

        Raises:
            InvalidAppKeyError: ``app_key`` isn't a valid app key.
            AppNotFoundError: No app with this key is configured.
            InstanceNotFoundError: The app's config has no instance named ``instance``.
            BootstrapNotReleasedError: Apps can't be started yet; retry later. Not raised for a stop.
            AppBlockedError: The server's ``--app`` filter excludes this app. Not raised for a stop.
            NeedsRestartError: A targeted instance needs a hassette restart, so nothing was done to it. Not
                retryable until hassette restarts.
            ActionFailedError: The action failed on at least one targeted instance.
            HassetteTimeoutError: No answer in time. The action may still be waiting, still be running, or have run.
        """
        path = app_target_path(app_key, instance)
        return await self._transport.request("POST", f"{path}/{path_segment(action)}", ActionResponse)

    async def reload_all(self) -> ReloadResponse:
        """Load edited app code and config, and restart every running or failed app.

        The server reads its config again, imports all app code again, helpers included, and restarts the apps even
        when no file changed. An app stopped by hand stays stopped. It answers once every app has restarted, which can
        take longer than the client's ``request_timeout``: use a second client with a longer ``request_timeout`` on
        the same session for it.

        It answers normally even when some apps failed, so check that every entry in ``apps`` has the
        result ``succeeded``.

        After a timeout or connection error the outcome is unknown, and the reload may still be waiting or running.
        Sending it again can restart every app a second time, so check ``get_apps()`` first.

        Raises:
            BootstrapNotReleasedError: Apps can't be started yet; retry later.
            ReloadConfigInvalidError: The server's config on disk is invalid. No app was reloaded.
            HassetteTimeoutError: No answer in time. The reload may still be waiting, still be running, or have run.
        """
        return await self._transport.request("POST", "/api/apps/reload", ReloadResponse)

    async def reload_changed(self) -> ReloadResponse:
        """Load edited app code and config, and restart only the apps an edit affects.

        The server reads its config and app files again. An app is affected when its file, a file it imports, or its
        config changed. The rest keep running, and an app stopped by hand stays stopped. ``reload_all()`` restarts
        everything instead, which also loads an edit the server can't tie to an app, such as one to a file imported by
        a computed name.

        It answers once every affected app has restarted, which can take longer than the client's ``request_timeout``:
        use a second client with a longer ``request_timeout`` on the same session for it.

        It answers normally even when some apps failed, so check that every entry in ``apps`` has the
        result ``succeeded``. ``apps`` is empty when nothing had changed.

        After a timeout or connection error the outcome is unknown, and the reload may still be waiting or running.
        Sending it again is safe: it restarts only what has changed since.

        Raises:
            BootstrapNotReleasedError: Apps can't be started yet; retry later.
            ReloadConfigInvalidError: The server's config on disk is invalid. No app was reloaded.
            HassetteTimeoutError: No answer in time. The reload may still be waiting, still be running, or have run.
        """
        body = ReloadRequest(changed_only=True)
        return await self._transport.request("POST", "/api/apps/reload", ReloadResponse, body=body)

    async def set_debug_capture(
        self, app_key: str, enabled: bool, *, instance: str | None = None
    ) -> DebugCaptureResponse:
        """Turn debug capture on or off for an app, or one of its instances.

        While capture is on, the instance and the framework loggers it owns log at ``DEBUG`` and every line is
        stored, until it is turned off or hassette restarts. A stopped instance gets its levels when it starts.
        Sending the same request again is safe, and the server answers it while another action is running.

        Args:
            app_key: The app to act on.
            enabled: Whether capture should be on.
            instance: An instance name, to act on that instance alone. ``None`` acts on every instance; turning
                capture off app-wide also ends it for names no longer in the app's config.

        Raises:
            InvalidAppKeyError: ``app_key`` isn't a valid app key.
            AppNotFoundError: No app with this key is configured.
            InstanceNotFoundError: The app's config has no instance named ``instance``.
        """
        path = app_target_path(app_key, instance)
        body = DebugCaptureRequest(enabled=enabled)
        return await self._transport.request("PUT", f"{path}/debug", DebugCaptureResponse, body=body)

    async def press_button(self, app_key: str, instance: str, key: str) -> EntityCommandResponse:
        """Press a button an app instance declared through ``self.integration``, running its ``on_press`` handler.

        The server answers as soon as the press's command event is published, not once the handler has run. Commands are
        accepted while the instance is running, and may be accepted briefly around its start and stop. After a
        timeout or connection error the outcome is unknown, and sending it again may press the button twice.

        Args:
            app_key: The app that declares the button.
            instance: The instance that declares it.
            key: The button's key.

        Raises:
            InvalidAppKeyError: ``app_key`` isn't a valid app key.
            AppNotFoundError: No app with this key exists.
            InstanceNotFoundError: The app has no instance named ``instance``.
            InstanceNotRunningError: The instance exists but isn't running.
            EntityNotDeclaredError: The instance declares no button with this key.
        """
        path = f"{app_target_path(app_key, instance)}/buttons/{path_segment(key)}/press"
        return await self._transport.request("POST", path, EntityCommandResponse)

    async def set_switch(self, app_key: str, instance: str, key: str, on: bool) -> EntityCommandResponse:
        """Turn on or off a switch an app instance declared through ``self.integration``.

        Runs the switch's ``on_toggle`` handler with ``on``; the handler sets the switch's state itself. The
        server answers as soon as the command event is published, not once the handler has run. Commands are
        accepted while the instance is running, and may be accepted briefly around its start and stop. Sending it
        again after a timeout or connection error runs the handler again with the same ``on``.

        Args:
            app_key: The app that declares the switch.
            instance: The instance that declares it.
            key: The switch's key.
            on: ``True`` to turn it on, ``False`` to turn it off.

        Raises:
            InvalidAppKeyError: ``app_key`` isn't a valid app key.
            AppNotFoundError: No app with this key exists.
            InstanceNotFoundError: The app has no instance named ``instance``.
            InstanceNotRunningError: The instance exists but isn't running.
            EntityNotDeclaredError: The instance declares no switch with this key.
        """
        verb = "turn_on" if on else "turn_off"
        path = f"{app_target_path(app_key, instance)}/switches/{path_segment(key)}/{verb}"
        return await self._transport.request("POST", path, EntityCommandResponse)

    async def get_app_config(self, app_key: str) -> AppConfigResponse:
        """Get an app's configuration, with secret fields masked.

        Raises:
            InvalidAppKeyError: ``app_key`` isn't a valid app key.
            AppNotFoundError: No app with this key is configured.
        """
        return await self._transport.request("GET", f"{app_path(app_key)}/config", AppConfigResponse)

    async def get_app_source(self, app_key: str) -> AppSource:
        """Get the source code of an app's module.

        Raises:
            InvalidAppKeyError: ``app_key`` isn't a valid app key.
            AppNotFoundError: No app with this key is configured.
            SourceNotFoundError: The app's source file doesn't exist.
            PathTraversalError: The source path resolves outside the app directory.
            SourceUnavailableError: The source file exists but couldn't be read.
        """
        return await self._transport.request("GET", f"{app_path(app_key)}/source", AppSource)

    async def get_recent_logs(
        self,
        *,
        limit: int | None = None,
        app_key: str | None = None,
        instance_name: str | None = None,
        level: LogLevel | None = None,
        since: float | None = None,
        execution_id: str | None = None,
        author: QueryAuthor | None = None,
    ) -> list[LogEntry]:
        """Get recent log records.

        Args:
            limit: The most records to return.
            app_key: Only records emitted by this app. ``"__hassette__"`` selects the records no app owns.
            instance_name: Only records emitted by this app instance; requires ``app_key``. ``None`` covers every
                instance.
            level: Only records at this level. Without ``author``, framework lines below WARNING stay excluded
                whatever level this asks for; pass ``author="all"`` to see them.
            since: Only records at or after this Unix timestamp.
            execution_id: Only records emitted during this handler or job execution.
            author: ``"app"`` or ``"framework"`` lines only, or ``"all"``. ``None`` returns the server's default
                view: app-authored lines plus framework lines at WARNING and above.

        Raises:
            TelemetryUnavailableError: The log store couldn't be read.
        """
        params = {
            "limit": limit,
            "app_key": app_key,
            "instance_name": instance_name,
            "level": level,
            "since": since,
            "execution_id": execution_id,
            "author": author,
        }
        return await self._transport.request("GET", "/api/logs/recent", list[LogEntry], params=params)

    async def set_log_level(self, logger: str, level: LogLevel) -> LogLevelResponse:
        """Change a logger's level on the running server."""
        body = LogLevelRequest(logger=logger, level=level)
        return await self._transport.request("PUT", "/api/logs/level", LogLevelResponse, body=body)

    async def get_execution_detail(
        self, execution_id: str, *, limit: int | None = None, author: QueryAuthor | None = None
    ) -> ExecutionDetailResponse:
        """Get one handler or job execution: its record, the API writes it made, and its log records.

        ``execution`` is ``None`` while the record isn't written yet (records are written in batches, so it can
        lag the logs by a few seconds) or after retention removed it.

        Args:
            execution_id: The handler or job execution.
            limit: The most API writes, and separately the most log records, to return.
            author: ``"app"`` or ``"framework"`` lines only, or ``"all"``. ``None`` returns the server's default
                view: app-authored lines plus framework lines at WARNING and above. Doesn't filter API writes.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        path = f"/api/executions/{path_segment(execution_id)}"
        params = {"limit": limit, "author": author}
        return await self._transport.request("GET", path, ExecutionDetailResponse, params=params)

    async def get_target_calls(
        self,
        *,
        search: str | None = None,
        target_kind: CallTargetKind | None = None,
        target_id: str | None = None,
        since: float | None = None,
        limit: int | None = None,
    ) -> TargetCallsResponse:
        """Get the newest recorded calls to matching targets: which app made each, and what triggered it.

        Args:
            search: Only targets whose friendly name or id contains this, ignoring case. An underscore in an id
                also matches a space.
            target_kind: Only targets of this kind, such as ``"entity"`` or ``"area"``.
            target_id: Only the target with this id; requires ``target_kind``.
            since: Only calls sent at or after this Unix timestamp.
            limit: The most calls to return. ``total`` in the response counts them all.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        params = {
            "search": search,
            "target_kind": target_kind,
            "target_id": target_id,
            "since": since,
            "limit": limit,
        }
        return await self._transport.request("GET", "/api/calls", TargetCallsResponse, params=params)

    async def get_called_targets(self, *, search: str | None = None, since: float | None = None) -> list[CalledTarget]:
        """Get each target that recorded calls named, with its count, most recently called first.

        Args:
            search: Only targets whose friendly name or id contains this, ignoring case. An underscore in an id
                also matches a space.
            since: Only calls sent at or after this Unix timestamp.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        params = {"search": search, "since": since}
        return await self._transport.request("GET", "/api/calls/targets", list[CalledTarget], params=params)

    # house-lint: ignore-next[HSL104] - a public method spells out its filters for callers and their editors
    async def get_timeline(
        self,
        *,
        since: float | None = None,
        until: float | None = None,
        app_key: str | None = None,
        instance_name: str | None = None,
        include: Sequence[TimelineEntryType] | None = None,
        handler: Sequence[str] | None = None,
        show: Sequence[TimelineShow] | None = None,
        search: str | None = None,
        routine: bool | None = None,
        miss_reason: Sequence[ListenerMissReason] | None = None,
        fold_failures: bool | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> TimelineResponse:
        """Get the framework timeline: what Hassette recorded happening, newest first.

        It reports recorded rows and draws no conclusions. Near misses are stored about 30 seconds after the drop.

        Args:
            since: Only rows at or after this Unix timestamp.
            until: Only rows at or before this Unix timestamp, except a near-miss hour that began before it.
            app_key: Only this app's rows, plus restarts, service failures and connection changes. Adds its near
                misses and writes, which are otherwise left out, except that ``include``, ``handler``,
                ``miss_reason`` or ``show="near_miss"`` can ask for near misses.
            instance_name: Only this instance of the app; requires ``app_key``.
            include: The entry types to list.
            handler: Only these handler or job methods' runs and near misses.
            show: Only rows matching one of these.
            search: Only runs, near misses and writes containing this, ignoring case.
            routine: ``False`` leaves out an interval job's successful runs with no refused call.
            miss_reason: Only near misses dropped for one of these reasons.
            fold_failures: ``True`` lists only the newest of a handler's or job's runs that failed with the same
                error, with how many there are in its ``repeats``. Ignored with ``search``.
            limit: The most entries to return.
            cursor: The previous page's ``next_cursor``; send the same filters with it.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        params = {
            "since": since,
            "until": until,
            "app_key": app_key,
            "instance_name": instance_name,
            "include": include,
            "handler": handler,
            "show": show,
            "search": search,
            "routine": None if routine is None else str(routine).lower(),
            "miss_reason": miss_reason,
            "fold_failures": None if fold_failures is None else str(fold_failures).lower(),
            "limit": limit,
            "cursor": cursor,
        }
        return await self._transport.request("GET", "/api/timeline", TimelineResponse, params=params)

    async def get_counter_history(
        self, *, since: float | None = None, until: float | None = None, current_session: bool = False
    ) -> CounterHistoryResponse:
        """Get what Hassette counted about itself: records it lost and error handlers that failed, over time.

        Counts are saved in the background, so the newest can take half a minute to show.

        Args:
            since: Only slices last counted at or after this Unix timestamp.
            until: Only slices first counted at or before this Unix timestamp.
            current_session: Only what was counted since Hassette last started.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        params = {"since": since, "until": until, "current_session": "true" if current_session else None}
        return await self._transport.request("GET", "/api/diagnostics/counters", CounterHistoryResponse, params=params)

    async def get_listeners(
        self,
        *,
        app_key: str | None = None,
        instance_name: str | None = None,
        since: float | None = None,
        source_tier: QuerySourceTier | None = None,
    ) -> list[ListenerSummary]:
        """List bus listeners with their invocation statistics, across apps or for one.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        params = {"app_key": app_key, **telemetry_filters(instance_name, since, source_tier)}
        return await self._transport.request("GET", "/api/bus/listeners", list[ListenerSummary], params=params)

    async def get_config(self) -> ConfigSchemaResponse:
        """Get the server's configuration schema and values, with secret fields masked."""
        return await self._transport.request("GET", "/api/config", ConfigSchemaResponse)

    async def get_telemetry_status(self) -> TelemetryStatusResponse:
        """Check whether the telemetry store is healthy.

        Returns the status model whether the server answers 200 or 503 (degraded); read its fields
        rather than catching an error.
        """
        return await self._transport.request(
            "GET", "/api/telemetry/status", TelemetryStatusResponse, status_model_on_503=True
        )

    async def get_app_health(
        self,
        app_key: str,
        *,
        instance_name: str | None = None,
        since: float | None = None,
        source_tier: QuerySourceTier | None = None,
    ) -> AppHealth:
        """Get an app instance's handler and job health. ``app_key="__hassette__"`` reports the framework.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        path = telemetry_app_path(app_key, "health")
        params = telemetry_filters(instance_name, since, source_tier)
        return await self._transport.request("GET", path, AppHealth, params=params)

    async def get_app_listeners(
        self,
        app_key: str,
        *,
        instance_name: str | None = None,
        since: float | None = None,
        source_tier: QuerySourceTier | None = None,
    ) -> list[ListenerSummary]:
        """List an app instance's bus listeners with their invocation statistics.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        path = telemetry_app_path(app_key, "listeners")
        params = telemetry_filters(instance_name, since, source_tier)
        return await self._transport.request("GET", path, list[ListenerSummary], params=params)

    async def get_app_activity(
        self,
        app_key: str,
        *,
        instance_name: str | None = None,
        limit: int | None = None,
        since: float | None = None,
        source_tier: QuerySourceTier | None = None,
    ) -> list[ActivityFeedEntry]:
        """Get an app's recent handler and job executions.

        Args:
            app_key: The app.
            instance_name: One instance only. ``None`` covers every instance.
            limit: The most entries to return.
            since: Only executions at or after this Unix timestamp.
            source_tier: ``"app"`` or ``"framework"`` executions only, or ``"all"``.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        path = telemetry_app_path(app_key, "activity")
        params = {"limit": limit, **telemetry_filters(instance_name, since, source_tier)}
        return await self._transport.request("GET", path, list[ActivityFeedEntry], params=params)

    async def get_app_jobs(
        self,
        app_key: str,
        *,
        instance_name: str | None = None,
        since: float | None = None,
        source_tier: QuerySourceTier | None = None,
    ) -> list[JobSummary]:
        """List an app instance's scheduled jobs with their execution statistics.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        path = telemetry_app_path(app_key, "jobs")
        params = telemetry_filters(instance_name, since, source_tier)
        return await self._transport.request("GET", path, list[JobSummary], params=params)

    async def get_app_blocking_findings(
        self, app_key: str, *, instance_name: str | None = None, since: float | None = None
    ) -> BlockingFindingsResponse:
        """Get the blocking findings attributed to an app's handlers and jobs.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        path = telemetry_app_path(app_key, "blocking")
        params = telemetry_filters(instance_name, since)
        return await self._transport.request("GET", path, BlockingFindingsResponse, params=params)

    async def get_blocking_findings(self, *, since: float | None = None) -> BlockingFindingsResponse:
        """Get the blocking findings across every app.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        path = "/api/telemetry/blocking/findings"
        return await self._transport.request("GET", path, BlockingFindingsResponse, params={"since": since})

    async def get_unattributed_blocking(self, *, since: float | None = None) -> UnattributedBlockingResponse:
        """Get event-loop stalls that couldn't be attributed to a handler or job.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        path = "/api/telemetry/blocking/unattributed"
        return await self._transport.request("GET", path, UnattributedBlockingResponse, params={"since": since})

    async def get_executions(
        self, *, kind: ExecutionKind | None = None, limit: int | None = None, since: float | None = None
    ) -> list[Execution]:
        """Get recent handler and job executions across every app.

        Args:
            kind: ``"handler"`` or ``"job"`` executions only. ``None`` returns both.
            limit: The most executions to return.
            since: Only executions at or after this Unix timestamp.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        params = {"kind": kind, "limit": limit, "since": since}
        return await self._transport.request("GET", "/api/telemetry/executions", list[Execution], params=params)

    async def get_listener_executions(
        self, listener_id: int, *, limit: int | None = None, since: float | None = None
    ) -> list[Execution]:
        """Get one bus listener's recent executions.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        path = f"/api/telemetry/listener/{path_segment(listener_id)}/executions"
        return await self._transport.request("GET", path, list[Execution], params={"limit": limit, "since": since})

    async def get_listener_misses(
        self, listener_id: int, *, limit: int | None = None, since: float | None = None
    ) -> list[ListenerMiss]:
        """Get one bus listener's near-misses: hourly rollups of events that reached it and didn't run it.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        path = f"/api/telemetry/listener/{path_segment(listener_id)}/misses"
        return await self._transport.request("GET", path, list[ListenerMiss], params={"limit": limit, "since": since})

    async def get_job_executions(
        self, job_id: int, *, limit: int | None = None, since: float | None = None
    ) -> list[Execution]:
        """Get one scheduled job's recent executions.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        path = f"/api/telemetry/job/{path_segment(job_id)}/executions"
        return await self._transport.request("GET", path, list[Execution], params={"limit": limit, "since": since})

    async def get_execution(self, execution_id: str) -> Execution | None:
        """Get one execution, or ``None`` if no execution has this ID.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        path = f"/api/telemetry/execution/{path_segment(execution_id)}"
        return await self._transport.request("GET", path, Execution | None)

    async def get_app_grid(self, *, since: float | None = None) -> AppGridResponse:
        """Get every app with its status and activity summary, as the dashboard's app grid shows them.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        return await self._transport.request("GET", "/api/telemetry/app-grid", AppGridResponse, params={"since": since})

    async def get_jobs(
        self, *, since: float | None = None, source_tier: QuerySourceTier | None = None
    ) -> list[JobSummary]:
        """List scheduled jobs across every app with their execution statistics.

        Raises:
            TelemetryUnavailableError: The telemetry store couldn't be read.
        """
        params = {"since": since, "source_tier": source_tier}
        return await self._transport.request("GET", "/api/scheduler/jobs", list[JobSummary], params=params)

    async def trigger_job(self, job_id: int) -> JobTriggerResponse:
        """Run a scheduled job now, outside its schedule.

        The server answers as soon as the run is dispatched. After a timeout or connection error the
        outcome is unknown, and sending it again may run the job twice.

        Raises:
            JobNotRegisteredError: The job has no live registration.
        """
        path = f"/api/scheduler/jobs/{path_segment(job_id)}/trigger"
        return await self._transport.request("POST", path, JobTriggerResponse)


def app_path(app_key: str) -> str:
    """Return the path of one app's routes, ``/api/apps/{app_key}``."""
    return f"/api/apps/{path_segment(app_key)}"


def app_target_path(app_key: str, instance: str | None) -> str:
    """Return the routes path of an app, or of one of its instances when ``instance`` is given."""
    path = app_path(app_key)
    return path if instance is None else f"{path}/instances/{path_segment(instance)}"


def telemetry_app_path(app_key: str, resource: str) -> str:
    """Return the path of one app's telemetry ``resource``, such as ``"health"`` or ``"jobs"``."""
    return f"/api/telemetry/app/{path_segment(app_key)}/{resource}"


def telemetry_filters(
    instance_name: str | None, since: float | None, source_tier: QuerySourceTier | None = None
) -> dict[str, str | int | float | None]:
    """Return the instance, time and source-tier query filters shared by the telemetry routes."""
    return {"instance_name": instance_name, "since": since, "source_tier": source_tier}
