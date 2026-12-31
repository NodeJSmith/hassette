"""HTTP client wrapper for hassette CLI commands.

Wraps ``httpx2.Client`` (synchronous) with:
- Base URL construction from HassetteConfig (bind-all address substitution)
- Explicit timeouts on every request
- Pydantic model deserialization
- Structured error handling (human mode: Rich on stderr; JSON mode: stdout JSON)
- ``--app`` endpoint routing (global vs. per-app telemetry paths)
- ``--instance`` name check via app list lookup
"""

import json
from http import HTTPStatus
from typing import Any, Literal, NoReturn, TypeVar, overload
from urllib.parse import quote

import httpx2 as httpx
from hassette_wire import (
    LENIENT_CONTEXT,
    ActionResponse,
    AppAction,
    AppInstance,
    AppListResponse,
    ProblemCode,
    ReloadRequest,
    ReloadResponse,
)
from pydantic import BaseModel, ValidationError
from rich.markup import escape

import hassette.cli.output as cli_output
from hassette.cli.client_errors import ErrorContext, emit_usage_error
from hassette.cli.context import CLIContext
from hassette.cli.target import Connection, resolve_connection
from hassette.config.config import HassetteConfig
from hassette.config.state import describe_rejection
from hassette.exceptions import ConfigError, FatalError

ACTION_TIMEOUT_HINT = ". The action may still run: check with `hassette app` before sending it again"
"""Added when a start, stop or reload times out: a client giving up doesn't end an action that waits on the server."""

DEFAULT_TIMEOUT = 10.0

APP_GRID_PATH = "/api/telemetry/app-grid"

APPS_PATH = "/api/apps"

TELEMETRY_APP_PATH = "/api/telemetry/app"

T = TypeVar("T")
M = TypeVar("M", bound=BaseModel)


def app_route_path(app_key: str, instance: str | None = None) -> str:
    """The app-scoped API path for ``app_key``, or the instance-scoped one when ``instance`` is given.

    Each name is percent-encoded whole, ``/`` included, so no app key or instance name can change the route.
    """
    path = f"{APPS_PATH}/{quote(app_key, safe='')}"
    if instance is None:
        return path
    return f"{path}/instances/{quote(instance, safe='')}"


def telemetry_app_path(app_key: str, resource: str) -> str:
    """The path of ``app_key``'s telemetry ``resource``, such as ``"listeners"``, the key percent-encoded."""
    return f"{TELEMETRY_APP_PATH}/{quote(app_key, safe='')}/{resource}"


def execution_path(execution_id: str) -> str:
    """The detail path of execution ``execution_id``, the id percent-encoded whole so it can't change the route."""
    return f"/api/executions/{quote(execution_id, safe='')}"


def query_params(**values: Any) -> dict[str, Any]:
    """Build a query-parameter dict from CLI flags, dropping every flag left unset.

    Commands share one convention: an unset flag is ``None`` and must not reach the server,
    so the endpoint applies its own default. Writing that as ``query_params(since=since,
    limit=limit)`` keeps the mapping from flag to query key on one line per command instead
    of an ``if x is not None`` block per flag.
    """
    return {key: value for key, value in values.items() if value is not None}


def parse_wire[M: BaseModel](model: type[M], data: Any) -> M:
    """Validate a server response body against a wire model, tolerating a newer server's vocabulary.

    The CLI supports talking to a newer server, so every parse goes through
    ``LENIENT_CONTEXT``: an enum value this CLI doesn't know arrives as ``UnknownValue``
    instead of failing validation. Route every wire parse through here so no call site can
    drop the context.
    """
    return model.model_validate(data, context=LENIENT_CONTEXT)


def parse_wire_list[M: BaseModel](model: type[M], raw: list[Any]) -> list[M]:
    """Validate each element of a list response with :func:`parse_wire`."""
    return [parse_wire(model, entry) for entry in raw]


class HassetteCLIClient:
    """Synchronous HTTP client for querying the hassette REST API."""

    def __init__(
        self,
        config: HassetteConfig,
        json_mode: bool,
        debug_mode: bool = False,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        *,
        server_url_flag: str | None = None,
        verify_ssl_flag: bool | None = None,
        connection: Connection | None = None,
    ) -> None:
        # Set before any resolution runs so a FatalError raised below (bad --server-url,
        # damaged saved logins, a non-header-safe credential) renders via error_usage()
        # in the right format instead of a bare traceback.
        self.json_mode = json_mode
        self.debug_mode = debug_mode
        self.timeout = timeout
        self._success_echoed = False

        try:
            connection = connection or resolve_connection(
                config, server_url_flag=server_url_flag, verify_ssl_flag=verify_ssl_flag
            )
        except FatalError as exc:
            self.error_usage(str(exc))
        target, credential = connection.target, connection.credential

        self.base_url = target.base_url
        self.display_url = target.display_url
        self.is_loopback = target.is_loopback
        self.errors = ErrorContext(
            json_mode=json_mode,
            debug_mode=debug_mode,
            display_url=target.display_url,
            is_loopback=target.is_loopback,
            insecure_source=connection.insecure_source,
            credential_source_label=credential.source if credential is not None else None,
        )
        headers = {"Authorization": f"Bearer {credential.token}"} if credential is not None else {}
        self._client = httpx.Client(
            base_url=self.base_url, transport=transport, headers=headers, verify=target.verify_ssl
        )

    def close(self) -> None:
        """Close the underlying HTTP client and release its pooled connections."""
        self._client.close()

    def _send(
        self,
        method: Literal["GET", "POST", "PUT"],
        path: str,
        params: dict[str, Any] | None = None,
        body: BaseModel | None = None,
        timeout_hint: str = "",
        timeout: httpx.Timeout | None = None,
    ) -> httpx.Response:
        """Perform an HTTP request, translating transport failures into a usage-error exit.

        Shared by :meth:`get`, :meth:`post`, :meth:`put` and :meth:`post_reload` — the only difference between them
        is what happens to the response afterward (status/503 handling, deserialization
        target), not how connection failures become a ``SystemExit``. :meth:`try_fetch_app_list`
        is the one intentional exception: it needs failures to return ``None`` rather than exit,
        so it calls ``self._client`` directly instead of going through this method.
        """
        request_timeout = timeout or self.timeout
        try:
            if method == "GET":
                response = self._client.get(path, params=params, timeout=request_timeout)
            else:
                send = self._client.put if method == "PUT" else self._client.post
                content = body.model_dump_json() if body is not None else None
                headers = {"Content-Type": "application/json"} if body is not None else None
                response = send(path, content=content, headers=headers, timeout=request_timeout)
        except httpx.ConnectError as exc:
            self.errors.handle_network_error(f"Connection refused: {self.display_url} ({exc})")
        except httpx.TimeoutException:
            self.errors.handle_network_error(
                f"Request timed out after {self.timeout}s connecting to {self.display_url}{timeout_hint}"
            )
        except httpx.RequestError as exc:
            self.errors.handle_network_error(f"Network error: {exc}")
        return response

    @overload
    def get(
        self, path: str, model: type[dict], params: dict[str, Any] | None = None, *, tolerate_503: bool = False
    ) -> dict[str, Any]: ...

    @overload
    def get(
        self, path: str, model: type[list], params: dict[str, Any] | None = None, *, tolerate_503: bool = False
    ) -> list[Any]: ...

    @overload
    def get(
        self, path: str, model: type[T], params: dict[str, Any] | None = None, *, tolerate_503: bool = False
    ) -> T: ...

    def get(
        self,
        path: str,
        model: type[T],
        params: dict[str, Any] | None = None,
        *,
        tolerate_503: bool = False,
    ) -> T | dict[str, Any] | list[Any]:
        """Perform a GET request, deserialize the response, and handle errors.

        Args:
            path: API path to request, relative to the resolved server URL.
            model: Pydantic model class or ``list``/``dict`` for raw responses.
            params: Optional query parameters to send with the request.
            tolerate_503: When ``True``, a 503 response is deserialized and returned
                rather than treated as an error. Use for human-inspection commands
                whose endpoint returns 503 with a valid status body (e.g. a degraded
                DB). The body is the source of truth, not the HTTP status.

        Raises:
            SystemExit: On HTTP 4xx/5xx (code 1), network errors (code 2), or a
                successful-looking response whose body is not valid JSON or doesn't match
                ``model`` (code 1). A 503 is exempt from the error path when
                ``tolerate_503=True``.
        """
        response = self._send("GET", path, params=params)

        is_tolerated_503 = tolerate_503 and response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
        if not response.is_success and not is_tolerated_503:
            self.errors.handle_http_error(response)

        result = self._deserialize(response, model)
        self._echo_success_target_and_warnings()
        return result

    def _deserialize(self, response: httpx.Response, model: type[T]) -> Any:
        """Parse ``response`` into ``model`` (or return the raw JSON for ``dict``/``list``), exiting on failure.

        Only reached with a 2xx response or a 503 that :meth:`get` was told to tolerate.
        """
        try:
            data = response.json()
            if model is dict or model is list:
                return data
            # model is a BaseModel subclass here (dict/list handled above); pyright can't narrow T.
            return parse_wire(model, data)  # pyright: ignore[reportArgumentType]
        except (json.JSONDecodeError, ValidationError, UnicodeDecodeError) as exc:
            # A tolerated 503 (the only non-2xx status that gets here) can carry a body that
            # isn't the expected status payload — a proxy/LB HTML error page (non-JSON) or JSON
            # of the wrong shape. Route it to the normal HTTP-error exit instead of crashing.
            # UnicodeDecodeError covers a 2xx/tolerated-503 body that isn't valid UTF-8 —
            # response.json() decodes before parsing, so malformed bytes raise this instead
            # of JSONDecodeError.
            if not response.is_success:
                self.errors.handle_http_error(response)
            # Any other successful-looking response (2xx) with an unusable body means the
            # CLI isn't actually talking to a compatible hassette instance — wrong
            # --server-url (an unrelated service or reverse proxy answering with a 200), or
            # CLI/server version skew. Surface that as a clean CLI error instead of letting
            # the parse exception propagate as a raw traceback.
            self.errors.handle_malformed_response(response, exc)

    def post(self, path: str, model: type[M], *, body: BaseModel | None = None, timeout_hint: str = "") -> M:
        """Perform a POST request to a mutation endpoint, deserialize, and handle errors.

        For routes that take no query params and respond with a single wire model on success.

        Args:
            path: API path of the mutation endpoint, relative to the resolved server URL.
            model: The wire model the endpoint returns on success.
            body: The request body, sent as JSON; none for most routes.
            timeout_hint: Added to the error when the request times out.

        Raises:
            SystemExit: On HTTP 4xx/5xx (code 1), network errors (code 2), or a
                successful-looking response whose body is not valid JSON or doesn't match
                ``model`` (code 1).
        """
        return self._parse_mutation(self._send("POST", path, body=body, timeout_hint=timeout_hint), model)

    def put(self, path: str, model: type[M], body: BaseModel) -> M:
        """Perform a PUT request that sets a state, deserialize, and handle errors like :meth:`post`.

        Args:
            path: API path of the endpoint, relative to the resolved server URL.
            model: The wire model the endpoint returns on success.
            body: The request body, sent as JSON.
        """
        return self._parse_mutation(self._send("PUT", path, body=body), model)

    def try_delete(self, path: str) -> str | None:
        """Best-effort DELETE that never exits. Returns why it failed, or ``None`` when it worked."""
        try:
            response = self._client.delete(path, timeout=self.timeout)
        except httpx.RequestError as exc:
            return f"request failed: {exc}"
        return None if response.is_success else f"HTTP {response.status_code}"

    def try_revoke_own_token(self, path: str) -> str | None:
        """:meth:`try_delete` for the token this client sends, which is also done when hassette no longer knows it.

        Only hassette's own 401 says that. A proxy in front of it can answer one too.
        """
        try:
            response = self._client.delete(path, timeout=self.timeout)
        except httpx.RequestError as exc:
            return f"request failed: {exc}"
        if response.is_success or problem_code(response) == ProblemCode.NOT_AUTHENTICATED:
            return None
        return f"HTTP {response.status_code}"

    def _parse_mutation(self, response: httpx.Response, model: type[M]) -> M:
        """Exit on an error status or a malformed body, else return the parsed ``model``."""
        if not response.is_success:
            self.errors.handle_http_error(response)

        try:
            result = parse_wire(model, response.json())
        except (json.JSONDecodeError, ValidationError, UnicodeDecodeError) as exc:
            # Mirrors get()'s malformed-response handling above — a 2xx response we can't
            # parse into ``model`` means the same thing there does: wrong --server-url, or
            # CLI/server version skew.
            self.errors.handle_malformed_response(response, exc)

        self._echo_success_target_and_warnings()
        return result

    def post_with_instance_routing(
        self, app_key: str, action: AppAction, instance: str | None = None
    ) -> ActionResponse:
        """Perform a POST to an app mutation endpoint, routing to the app- or instance-scoped path.

        Mirrors :meth:`get_with_app_routing`'s app-level-vs-instance-scoped path selection, but
        for POST action endpoints (start/stop/reload). Unlike the GET side, checking the name
        can't happen inside this method: the caller checks it (:meth:`require_known_instance`)
        before building a confirmation prompt, which comes *before* this mutating POST runs.

        Args:
            app_key: The app key to act on.
            action: One of ``"start"``, ``"stop"``, ``"reload"``.
            instance: The instance name, or ``None`` for an app-level action.

        Returns:
            The deserialized :class:`~hassette_wire.ActionResponse`.
        """
        return self.post(
            f"{app_route_path(app_key, instance)}/{action}",
            ActionResponse,
            timeout_hint=ACTION_TIMEOUT_HINT,
        )

    def post_reload(self, *, changed_only: bool) -> ReloadResponse:
        """POST the reload of every app, or of the changed ones, and wait for its answer however long the apps take.

        Connecting still fails after ``self.timeout``. Reading has no limit, so the CLI never gives up on a slow
        reload itself; interrupting it doesn't stop the reload.
        """
        response = self._send(
            "POST",
            f"{APPS_PATH}/reload",
            body=ReloadRequest(changed_only=True) if changed_only else None,
            timeout=httpx.Timeout(self.timeout, read=None),
        )
        return self._parse_mutation(response, ReloadResponse)

    def get_with_app_routing(
        self,
        global_path: str,
        per_app_resource: str,
        model: type[T],
        app_key: str | None = None,
        instance: str | None = None,
        extra_params: dict[str, Any] | None = None,
    ) -> T:
        """Perform a GET request with ``--app`` and ``--instance`` routing.

        - No ``app_key``: uses ``global_path``
        - ``app_key`` only: uses the app's telemetry ``per_app_resource`` path, the key percent-encoded
        - ``instance`` without ``app_key``: usage error, exits non-zero
        - ``instance`` + ``app_key``: checks the name, adds it as the ``instance_name`` param

        Args:
            global_path: API path for the global (no app filter) case.
            per_app_resource: The per-app telemetry resource, such as ``"listeners"``.
            model: Pydantic model class or ``list``/``dict`` for raw responses.
            app_key: Optional app key filter.
            instance: Optional instance name.
            extra_params: Additional query parameters to include.

        Returns:
            Deserialized response.
        """
        params: dict[str, Any] = dict(extra_params or {})

        if instance is not None and app_key is None:
            self.error_usage("--instance requires --app to be specified")

        if app_key is None:
            path = global_path
        else:
            path = telemetry_app_path(app_key, per_app_resource)

            if instance is not None:
                params["instance_name"] = self.require_known_instance(app_key, instance)

        return self.get(path, model, params=params)

    def try_fetch_app_list(self) -> AppListResponse | None:
        """Best-effort ``GET /api/apps`` that never exits the process.

        ``/api/apps`` returns a 503 ``database_unavailable`` problem when the DB is
        unavailable. Callers use this for lookups that must not block the command they support:
        any failure (network error, non-2xx status, unparseable body) returns ``None`` rather than
        calling ``sys.exit``.
        """
        app_list, _reason = self.try_get_nullable(APPS_PATH, AppListResponse)
        return app_list

    def try_get_nullable(self, path: str, model: type[M]) -> tuple[M | None, str | None]:
        """Best-effort GET for an endpoint whose body is a ``model`` or JSON ``null``; never exits.

        Returns ``(value, None)`` on success, ``(None, None)`` when the body is ``null``, and
        ``(None, reason)`` when the request fails (network error, non-2xx status, unusable body),
        so a supporting lookup can't stop the command it supports or write an error to stdout.
        """
        try:
            response = self._client.get(path, timeout=self.timeout)
        except httpx.RequestError as exc:
            return None, f"request failed ({exc})"

        if not response.is_success:
            return None, f"HTTP {response.status_code}"

        try:
            body = response.json()
            if body is None:
                return None, None
            return parse_wire(model, body), None
        except (json.JSONDecodeError, ValidationError, UnicodeDecodeError) as exc:
            return None, f"unusable response body ({type(exc).__name__})"

    def _try_fetch_instances(self, app_key: str) -> list[AppInstance] | None:
        """The instances of ``app_key``, or ``None`` when the app list can't be read (see ``try_fetch_app_list``)."""
        app_list = self.try_fetch_app_list()
        if app_list is None:
            return None
        return [inst for app in app_list.apps if app.app_key == app_key for inst in app.instances]

    def _instance_not_found(self, app_key: str, instance: str, instances: list[AppInstance]) -> NoReturn:
        names = ", ".join(repr(inst.instance_name) for inst in instances) if instances else "(none)"
        self.error_usage(f"Instance {instance!r} not found for app {app_key!r}. Available instances: {names}")

    def _find_by_name(self, instances: list[AppInstance], name: str) -> AppInstance | None:
        """Return the instance whose ``instance_name`` matches ``name`` (names are unique across the config)."""
        return next((inst for inst in instances if inst.instance_name == name), None)

    def require_known_instance(self, app_key: str, instance: str) -> str:
        """Return ``instance`` if ``app_key`` has it, so a typo errors instead of reading as "no activity".

        The server treats an unmatched name on a read as a plain filter, so this check is what catches it. An
        app list fetch that fails (e.g. a 503 from a degraded DB) skips the check rather than blocking a
        start, stop or reload, which have no telemetry dependency of their own; the server answers for the name.

        Raises:
            SystemExit: If the app list doesn't include ``instance``.
        """
        instances = self._try_fetch_instances(app_key)
        if instances is None or self._find_by_name(instances, instance) is not None:
            return instance
        return self._instance_not_found(app_key, instance, instances)

    def known_instance_or_none(self, app_key: str, instance: str | None) -> str | None:
        """``require_known_instance``, passing an unset ``--instance`` (every instance) through as ``None``."""
        return None if instance is None else self.require_known_instance(app_key, instance)

    def _echo_success_target_and_warnings(self) -> None:
        """Surface the resolved non-loopback target and any TLS-verification warning on success.

        Runs at most once per invocation.

        JSON mode prints the same lines: they go to stderr, so stdout still carries exactly the
        one JSON document the command's render function writes. The target is not added as a key
        to that document because most success outputs are bare JSON arrays with no envelope to
        hold it.
        """
        if self._success_echoed:
            return
        self._success_echoed = True
        if not self.is_loopback:
            cli_output.stderr_console.print(f"[dim]Target:[/dim] {self.display_url}", highlight=False)
        if self.errors.insecure_source is not None:
            self.errors.print_tls_warning()

    def error_usage(self, message: str) -> NoReturn:
        """Print a usage error and exit non-zero."""
        emit_usage_error(message, json_mode=self.json_mode)


def problem_code(response: httpx.Response) -> str | None:
    """The ``code`` of a hassette problem body, or ``None`` when the response isn't one."""
    try:
        return response.json().get("code")
    except (ValueError, AttributeError):
        return None


def load_client_config(ctx: CLIContext) -> HassetteConfig:
    """The config a CLI command finds its server with."""
    return HassetteConfig(token=None, strict_inputs=False, **ctx.config_location_kwargs())


def load_client_config_without_files(ctx: CLIContext, problem: ConfigError) -> HassetteConfig:
    """The config from everything but the config files, after they failed to load with ``problem``."""
    try:
        config = HassetteConfig(token=None, strict_inputs=False, config_file=[], env_file=[])
    except ConfigError:
        emit_usage_error(f"Invalid configuration: {problem}", json_mode=ctx.json_mode)
    cli_output.stderr_console.print(
        f"[yellow]Warning:[/yellow] {escape(describe_rejection(problem))}. Connecting without the config files; "
        "pass --server-url if the server isn't at the default address.",
        highlight=False,
    )
    return config


def make_client(ctx: CLIContext, *, tolerate_invalid_config: bool = False) -> HassetteCLIClient:
    """Create a CLI client from the default config (no HA token required).

    Unpacks a :class:`CLIContext` into the keyword arguments :func:`resolve_connection` accepts.

    Args:
        ctx: The CLI context for this invocation, carrying output mode, config file
            override paths, and the remote-target flags (``--server-url``,
            ``--no-verify-ssl``/``--verify-ssl``).
        tolerate_invalid_config: Connect even when the local config files are invalid, warning on stderr and
            using the environment, flags and defaults instead. Only for a command that reads: the files may
            name a different server than the one this then reaches.
    """
    try:
        config = load_client_config(ctx)
    except ConfigError as exc:
        if not tolerate_invalid_config:
            emit_usage_error(f"Invalid configuration: {exc}", json_mode=ctx.json_mode)
        config = load_client_config_without_files(ctx, exc)
    return HassetteCLIClient(
        config,
        json_mode=ctx.json_mode,
        debug_mode=ctx.debug_mode,
        server_url_flag=ctx.server_url,
        verify_ssl_flag=ctx.verify_ssl,
    )
