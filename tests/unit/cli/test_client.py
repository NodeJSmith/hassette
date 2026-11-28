"""Unit tests for the HassetteCLIClient HTTP client wrapper.

Complements test_client_credentials.py, which covers credential/auth tests split out of this file.
"""

import json
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from hassette_wire import ActionResponse, AppInstance, AppListResponse, ResourceStatus
from pydantic import BaseModel

from hassette.cli.client import HassetteCLIClient, app_route_path
from hassette.config.config import HassetteConfig
from hassette.config.models import DEFAULT_WEB_API_PORT, WebApiConfig
from tests.support.web_manifest_helpers import make_app_list_response, make_app_summary
from tests.unit.cli.conftest import APPS_ENDPOINT, REMOTE_SERVER_URL, capture_stderr, make_cli_config

BUS_LISTENERS_ENDPOINT = "/api/bus/listeners"
CRASH_ENDPOINT = "/api/crash"
HEALTH_ENDPOINT = "/api/health"
MISSING_ENDPOINT = "/api/missing"
APP_LISTENERS_ENDPOINT_TEMPLATE = "/api/telemetry/app/{app_key}/listeners"
TELEMETRY_STATUS_ENDPOINT = "/api/telemetry/status"

# Helpers


class SimpleModel(BaseModel):
    value: str


def make_transport(
    status_code: int = 200,
    body: Any = None,
    *,
    raise_exc: type[Exception] | None = None,
) -> httpx.MockTransport:
    """Build an httpx2.MockTransport that returns a fixed response."""
    if raise_exc is not None:

        def handler(request: httpx.Request) -> httpx.Response:
            raise raise_exc(f"mocked: {request.url}")

        return httpx.MockTransport(handler)

    json_body = json.dumps(body if body is not None else {})

    def _fixed_response(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code,
            content=json_body.encode(),
            headers={"content-type": "application/json"},
        )

    return httpx.MockTransport(_fixed_response)


def make_host_port_config(host: str = "127.0.0.1", port: int = DEFAULT_WEB_API_PORT) -> HassetteConfig:
    """Bare host/port config for base-URL construction tests.

    Narrower than the shared ``make_cli_config()`` (from ``conftest.py``) — no ``cli``/``data_dir``
    overrides, so it can't be used for credential or target-resolution tests. Reach for
    ``make_cli_config()`` unless a test only needs to vary ``web_api.host``/``web_api.port``.
    """
    return HassetteConfig(token=None, web_api=WebApiConfig(host=host, port=port))


def make_raw_body_client(
    content: bytes,
    *,
    status_code: int = 200,
    content_type: str | None = None,
    json_mode: bool = False,
    debug_mode: bool = False,
) -> HassetteCLIClient:
    """Build a default-target client whose every response returns ``content`` verbatim.

    The sibling of ``make_transport()``, for the malformed-response tests: ``make_transport()``
    JSON-encodes whatever body it is handed, so it cannot produce an HTML page, a bare ``not
    json`` string, or deliberately malformed UTF-8 bytes. Omit ``content_type`` to leave the
    header off entirely, as a proxy serving a raw error page would.

    Everything after ``content`` is keyword-only: ``make_transport()`` takes its status code
    first, so a positional second argument here would read as that helper's argument order
    while meaning something else.
    """
    headers = {"content-type": content_type} if content_type is not None else {}

    def _raw_response(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, content=content, headers=headers)

    return HassetteCLIClient(
        make_host_port_config(),
        json_mode=json_mode,
        debug_mode=debug_mode,
        transport=httpx.MockTransport(_raw_response),
    )


def make_app_list(instances: list[AppInstance], app_key: str = "my_app") -> AppListResponse:
    """Wrap ``instances`` in a single-app list, as ``/api/apps`` returns it."""
    app = make_app_summary(app_key=app_key, instance_count=len(instances), instances=instances)
    return make_app_list_response(apps=[app])


def url_capturing_client(
    app_list_instances: list[AppInstance] | None = None,
) -> tuple[HassetteCLIClient, list[str]]:
    """Build a default-target client plus the list its request URLs are recorded into.

    Every request answers with an empty JSON array, except that when ``app_list_instances`` is
    given, ``/api/apps`` serves those instances as a single-app list so the
    instance-name lookup can resolve. The empty array is enough for the downstream listener call,
    since the routing tests assert on the recorded URL rather than the payload.
    """
    app_list_body = (
        make_app_list(app_list_instances).model_dump_json().encode() if app_list_instances is not None else None
    )
    captured_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        captured_urls.append(url)
        if app_list_body is not None and APPS_ENDPOINT in url:
            return httpx.Response(200, content=app_list_body, headers={"content-type": "application/json"})
        return httpx.Response(200, content=b"[]", headers={"content-type": "application/json"})

    transport = httpx.MockTransport(handler)
    return HassetteCLIClient(make_host_port_config(), json_mode=False, transport=transport), captured_urls


def route_listeners(client: HassetteCLIClient, **kwargs: Any) -> Any:
    """Route a listener request through ``get_with_app_routing``.

    The global/per-app path pair is the same in every routing test — only ``app_key`` and
    ``instance`` are ever varied, so those stay at the call site.
    """
    return client.get_with_app_routing(
        global_path=BUS_LISTENERS_ENDPOINT,
        per_app_resource="listeners",
        model=list,
        **kwargs,
    )


def get_expecting_exit(client: HassetteCLIClient, path: str = HEALTH_ENDPOINT) -> tuple[Any, str]:
    """GET ``path`` expecting a SystemExit; return the exit code and the human-mode stderr."""
    with capture_stderr() as buf, pytest.raises(SystemExit) as exc_info:
        client.get(path, SimpleModel)
    return exc_info.value.code, buf.getvalue()


def get_json_error(
    client: HassetteCLIClient,
    capsys: pytest.CaptureFixture[str],
    path: str = HEALTH_ENDPOINT,
    *,
    expect_code: int | None = None,
) -> Any:
    """GET ``path`` on a json-mode client expecting a SystemExit; return the parsed error doc.

    Pass ``expect_code`` to also assert the exit status the client exited with.
    """
    with pytest.raises(SystemExit) as exc_info:
        client.get(path, SimpleModel)
    if expect_code is not None:
        assert exc_info.value.code == expect_code
    return json.loads(capsys.readouterr().out)


def stderr_for_successful_get(config: HassetteConfig, **client_kwargs: Any) -> str:
    """Return what a client built from ``config`` writes to stderr on a successful GET.

    The target echo and the TLS-verification warning are both success-path stderr output, so
    the response body itself never matters — only which config/flags produced the client.
    """
    client = HassetteCLIClient(
        config, json_mode=False, transport=make_transport(200, {"value": "hello"}), **client_kwargs
    )
    with capture_stderr() as buf:
        client.get(HEALTH_ENDPOINT, SimpleModel)
    return buf.getvalue()


def stderr_for_connect_error(config: HassetteConfig, **client_kwargs: Any) -> str:
    """Return what a client built from ``config`` writes to stderr when the server is unreachable.

    The connect-error path is the sibling of ``stderr_for_successful_get`` — the address echo, the
    full-base-URL report, and the TLS-verification warning all have to appear here too, so only the
    config/flags that produced the client ever vary between these tests.
    """
    client = HassetteCLIClient(
        config, json_mode=False, transport=make_transport(raise_exc=httpx.ConnectError), **client_kwargs
    )
    _code, stderr = get_expecting_exit(client)
    return stderr


def stderr_for_malformed_response(config: HassetteConfig, **client_kwargs: Any) -> str:
    """Return what a client built from ``config`` writes to stderr for an unusable 200 body.

    The third sibling of ``stderr_for_successful_get`` and ``stderr_for_connect_error``: a 200
    carrying valid JSON that doesn't match the requested model. The wrong-shape body is fixed —
    only the config/flags that produced the client ever vary between these tests.
    """
    client = HassetteCLIClient(
        config, json_mode=False, transport=make_transport(200, {"unexpected": "shape"}), **client_kwargs
    )
    _code, stderr = get_expecting_exit(client)
    return stderr


# Base URL construction & address substitution


class TestBaseUrl:
    def test_default_address(self) -> None:
        config = make_host_port_config()
        client = HassetteCLIClient(config, json_mode=False)
        assert client.base_url == f"http://127.0.0.1:{DEFAULT_WEB_API_PORT}"

    def test_bind_all_ipv4_substituted(self) -> None:
        config = make_host_port_config("0.0.0.0", DEFAULT_WEB_API_PORT)
        client = HassetteCLIClient(config, json_mode=False)
        assert client.base_url == f"http://127.0.0.1:{DEFAULT_WEB_API_PORT}"

    def test_bind_all_ipv6_substituted(self) -> None:
        config = make_host_port_config("::", 8080)
        client = HassetteCLIClient(config, json_mode=False)
        assert client.base_url == "http://[::1]:8080"

    def test_non_default_host_port(self) -> None:
        config = make_host_port_config("192.168.1.5", 9000)
        client = HassetteCLIClient(config, json_mode=False)
        assert client.base_url == "http://192.168.1.5:9000"


# Successful deserialization


class TestSuccessfulRequests:
    def test_returns_deserialized_pydantic_model(self) -> None:
        config = make_host_port_config()
        transport = make_transport(200, {"value": "hello"})
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        result = client.get("/test", SimpleModel)
        assert isinstance(result, SimpleModel)
        assert result.value == "hello"

    def test_returns_dict_for_dict_response(self) -> None:
        config = make_host_port_config()
        body = {"web_api": {"port": DEFAULT_WEB_API_PORT}}
        transport = make_transport(200, body)
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        result = client.get("/api/config", dict)
        assert isinstance(result, dict)
        assert "web_api" in result


# tolerate_503: 503 with a valid body is deserialized, not treated as an error


class TestTolerate503:
    def test_503_deserializes_body_when_tolerated(self) -> None:
        config = make_host_port_config()
        transport = make_transport(503, {"value": "degraded"})
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        result = client.get(TELEMETRY_STATUS_ENDPOINT, SimpleModel, tolerate_503=True)
        assert isinstance(result, SimpleModel)
        assert result.value == "degraded"

    def test_503_still_exits_when_not_tolerated(self) -> None:
        config = make_host_port_config()
        transport = make_transport(503, {"value": "degraded"})
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        with pytest.raises(SystemExit) as exc_info:
            client.get(TELEMETRY_STATUS_ENDPOINT, SimpleModel)
        assert exc_info.value.code == 1

    def test_500_still_exits_even_when_503_tolerated(self) -> None:
        config = make_host_port_config()
        transport = make_transport(500, {"detail": "boom"})
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        with pytest.raises(SystemExit) as exc_info:
            client.get(TELEMETRY_STATUS_ENDPOINT, SimpleModel, tolerate_503=True)
        assert exc_info.value.code == 1

    def test_503_with_non_json_body_exits_instead_of_crashing(self) -> None:
        """A tolerated 503 from a proxy/LB (HTML body, not JSON) exits cleanly, not a traceback."""
        client = make_raw_body_client(b"<html>503 Service Unavailable</html>", status_code=503)
        with pytest.raises(SystemExit) as exc_info:
            client.get(TELEMETRY_STATUS_ENDPOINT, SimpleModel, tolerate_503=True)
        assert exc_info.value.code == 1

    def test_503_with_wrong_shape_json_exits_instead_of_crashing(self) -> None:
        """A tolerated 503 whose JSON doesn't match the model exits cleanly, not a traceback."""
        config = make_host_port_config()
        transport = make_transport(503, {"unexpected": "shape"})
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        with pytest.raises(SystemExit) as exc_info:
            client.get(TELEMETRY_STATUS_ENDPOINT, SimpleModel, tolerate_503=True)
        assert exc_info.value.code == 1


# Malformed or model-incompatible 2xx responses (issue #1852)
#
# A 200 response can still be unusable: a non-JSON body (wrong --server-url pointing at an
# unrelated service, or a reverse proxy/LB serving an HTML page with a 200 status), or valid
# JSON that doesn't match the expected model (CLI/server version skew). Both must exit cleanly
# through the standard error surface instead of letting json.JSONDecodeError or pydantic's
# ValidationError propagate as a raw traceback.


class TestMalformedSuccessResponse:
    def test_non_json_200_body_exits_code_1(self) -> None:
        client = make_raw_body_client(b"<html>not json</html>")
        with pytest.raises(SystemExit) as exc_info:
            client.get(HEALTH_ENDPOINT, SimpleModel)
        assert exc_info.value.code == 1

    def test_non_json_200_body_prints_clean_error_human_mode(self) -> None:
        client = make_raw_body_client(b"<html>not json</html>")
        _code, stderr = get_expecting_exit(client)
        assert "Error" in stderr
        assert "not valid JSON" in stderr
        assert "Traceback" not in stderr

    def test_non_json_200_body_json_mode_error_envelope(self, capsys: pytest.CaptureFixture[str]) -> None:
        client = make_raw_body_client(b"<html>not json</html>", json_mode=True)
        parsed = get_json_error(client, capsys, expect_code=1)
        assert parsed["error"] is True
        assert parsed["status"] == 200
        assert "not valid JSON" in parsed["detail"]

    def test_valid_json_wrong_shape_200_exits_code_1(self) -> None:
        config = make_host_port_config()
        transport = make_transport(200, {"unexpected": "shape"})
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        with pytest.raises(SystemExit) as exc_info:
            client.get(HEALTH_ENDPOINT, SimpleModel)
        assert exc_info.value.code == 1

    def test_valid_json_wrong_shape_200_prints_clean_error_human_mode(self) -> None:
        stderr = stderr_for_malformed_response(make_host_port_config())
        assert "Error" in stderr
        assert "does not match the expected shape" in stderr
        assert "Traceback" not in stderr

    def test_valid_json_wrong_shape_200_json_mode_error_envelope(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = make_host_port_config()
        transport = make_transport(200, {"unexpected": "shape"})
        client = HassetteCLIClient(config, json_mode=True, transport=transport)
        parsed = get_json_error(client, capsys, expect_code=1)
        assert parsed["error"] is True
        assert parsed["status"] == 200
        assert "does not match the expected shape" in parsed["detail"]

    def test_non_loopback_shows_target(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path, cli_server_url=REMOTE_SERVER_URL)
        assert REMOTE_SERVER_URL in stderr_for_malformed_response(config)

    def test_non_utf8_200_body_prints_clean_error_human_mode(self) -> None:
        """A tolerated-503/2xx body with malformed UTF-8 bytes raises UnicodeDecodeError from
        response.json() (not JSONDecodeError) — must still route to the clean error path, not
        let the raw traceback escape.
        """
        client = make_raw_body_client(b'{"a": "\xff"}', content_type="application/json; charset=utf-8")
        _code, stderr = get_expecting_exit(client)
        assert "Error" in stderr
        assert "not valid UTF-8" in stderr
        assert "Traceback" not in stderr

    def test_non_utf8_200_body_debug_mode_shows_body_without_crashing(self) -> None:
        """The debug-mode body dump must decode leniently -- response.text would re-raise the
        same UnicodeDecodeError the malformed-response handler was built to catch.
        """
        client = make_raw_body_client(b'{"a": "\xff"}', content_type="application/json; charset=utf-8", debug_mode=True)
        _code, stderr = get_expecting_exit(client)
        assert "not valid UTF-8" in stderr
        assert "Body" in stderr

    def test_debug_mode_shows_url_and_body(self) -> None:
        stderr = stderr_for_malformed_response(make_host_port_config(), debug_mode=True)
        assert "GET" in stderr
        assert HEALTH_ENDPOINT in stderr
        assert '"unexpected"' in stderr

    def test_malformed_body_error_survives_rich_markup_without_debug(self) -> None:
        """The error line quotes the validation failure, which echoes the offending body value.

        Reached without --debug, so the escaping cannot rely on the debug dump's own handling.
        """
        config = make_host_port_config()
        transport = make_transport(200, {"unexpected": "[/bold] shape"})
        client = HassetteCLIClient(config, json_mode=False, debug_mode=False, transport=transport)
        _code, stderr = get_expecting_exit(client)
        assert "Traceback" not in stderr
        assert "not a valid hassette API response" in stderr


class TestPostMalformedResponse:
    """post() reuses get()'s _handle_malformed_response() path (see TestMalformedSuccessResponse
    above) -- these tests just confirm post() itself routes into it correctly.
    """

    def test_invalid_json_body_exits_instead_of_crashing(self) -> None:
        client = make_raw_body_client(b"not json", content_type="application/json")
        with pytest.raises(SystemExit) as exc_info:
            client.post("/api/apps/my_app/stop", ActionResponse)
        assert exc_info.value.code == 1

    def test_invalid_json_body_prints_clean_error_to_stderr(self) -> None:
        client = make_raw_body_client(b"not json", content_type="application/json")
        with capture_stderr() as buf, pytest.raises(SystemExit):
            client.post("/api/apps/my_app/stop", ActionResponse)
        assert "not valid JSON" in buf.getvalue()
        assert "Traceback" not in buf.getvalue()

    def test_schema_mismatch_exits_instead_of_crashing(self) -> None:
        """A 2xx response whose JSON doesn't match ActionResponse also routes through the shared handler."""
        config = make_host_port_config()
        transport = make_transport(200, {"unexpected": "shape"})
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        with pytest.raises(SystemExit) as exc_info:
            client.post("/api/apps/my_app/stop", ActionResponse)
        assert exc_info.value.code == 1

    def test_schema_mismatch_json_mode_writes_error_doc(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = make_host_port_config()
        transport = make_transport(200, {"unexpected": "shape"})
        client = HassetteCLIClient(config, json_mode=True, transport=transport)
        with pytest.raises(SystemExit) as exc_info:
            client.post("/api/apps/my_app/stop", ActionResponse)
        assert exc_info.value.code == 1
        parsed = json.loads(capsys.readouterr().out)
        assert parsed["error"] is True

    def test_valid_response_still_returns_action_response(self) -> None:
        """Control case: a well-formed 2xx body still deserializes normally."""
        config = make_host_port_config()
        body = ActionResponse(app_key="my_app", action="stop", instance_name=None, outcomes=[]).model_dump()
        transport = make_transport(200, body)
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        result = client.post("/api/apps/my_app/stop", ActionResponse)
        assert isinstance(result, ActionResponse)
        assert result.app_key == "my_app"


# HTTP error handling (human mode)


class TestHttpErrorsHumanMode:
    def test_404_exits_with_code_1(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = make_host_port_config()
        transport = make_transport(404, {"detail": "Not found"})
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        with pytest.raises(SystemExit) as exc_info:
            client.get(MISSING_ENDPOINT, SimpleModel)
        assert exc_info.value.code == 1

    def test_404_prints_to_stderr(self) -> None:
        config = make_host_port_config()
        transport = make_transport(404, {"detail": "Not found"})
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        _code, stderr = get_expecting_exit(client, MISSING_ENDPOINT)
        assert len(stderr) > 0

    def test_500_exits_with_code_1(self) -> None:
        config = make_host_port_config()
        transport = make_transport(500, {"detail": "Internal server error"})
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        with pytest.raises(SystemExit) as exc_info:
            client.get(CRASH_ENDPOINT, SimpleModel)
        assert exc_info.value.code == 1

    def test_nothing_on_stdout_for_http_error_human_mode(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = make_host_port_config()
        transport = make_transport(503, {"detail": "Service unavailable"})
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        with pytest.raises(SystemExit):
            client.get(HEALTH_ENDPOINT, SimpleModel)
        captured = capsys.readouterr()
        assert captured.out == ""

    @pytest.mark.parametrize("detail", [None, ""])
    def test_empty_detail_falls_back_to_response_text(self, detail: str | None) -> None:
        config = make_host_port_config()
        transport = make_transport(500, {"detail": detail, "title": "upstream exploded"})
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        _code, stderr = get_expecting_exit(client, CRASH_ENDPOINT)
        assert "upstream exploded" in stderr
        assert "Error 500: None" not in stderr


# HTTP error handling (json mode)


class TestHttpErrorsJsonMode:
    def test_404_json_error_structure(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = make_host_port_config()
        transport = make_transport(404, {"detail": "Not found"})
        client = HassetteCLIClient(config, json_mode=True, transport=transport)
        parsed = get_json_error(client, capsys, MISSING_ENDPOINT, expect_code=1)
        assert parsed["error"] is True
        assert parsed["status"] == 404
        assert "detail" in parsed

    def test_json_mode_error_nothing_on_stderr(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = make_host_port_config()
        transport = make_transport(500, {"detail": "boom"})
        client = HassetteCLIClient(config, json_mode=True, transport=transport)
        # In json mode, error goes to stdout only
        parsed = get_json_error(client, capsys, CRASH_ENDPOINT)
        assert parsed["error"] is True

    @pytest.mark.parametrize("detail", [None, ""])
    def test_empty_detail_falls_back_to_response_text(
        self, capsys: pytest.CaptureFixture[str], detail: str | None
    ) -> None:
        config = make_host_port_config()
        transport = make_transport(500, {"detail": detail, "title": "upstream exploded"})
        client = HassetteCLIClient(config, json_mode=True, transport=transport)
        parsed = get_json_error(client, capsys, CRASH_ENDPOINT, expect_code=1)
        assert "upstream exploded" in parsed["detail"]
        assert parsed["detail"] != "None"


# Network errors (connection refused / timeout)


class TestNetworkErrors:
    def test_connection_refused_exits_code_2(self) -> None:
        config = make_host_port_config()
        transport = make_transport(raise_exc=httpx.ConnectError)
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        with pytest.raises(SystemExit) as exc_info:
            client.get(HEALTH_ENDPOINT, SimpleModel)
        assert exc_info.value.code == 2

    def test_connection_refused_mentions_address_stderr(self) -> None:
        stderr = stderr_for_connect_error(make_host_port_config())
        assert "127.0.0.1" in stderr or str(DEFAULT_WEB_API_PORT) in stderr

    def test_timeout_exits_code_2(self) -> None:
        config = make_host_port_config()
        transport = make_transport(raise_exc=httpx.TimeoutException)
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        with pytest.raises(SystemExit) as exc_info:
            client.get(HEALTH_ENDPOINT, SimpleModel)
        assert exc_info.value.code == 2

    def test_read_timeout_reports_the_request_read_timeout(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = make_host_port_config()
        transport = make_transport(raise_exc=httpx.ReadTimeout)
        client = HassetteCLIClient(config, json_mode=True, transport=transport)
        with pytest.raises(SystemExit) as exc_info:
            client._send("POST", "/x", timeout=httpx.Timeout(3.0, read=120.0))
        assert exc_info.value.code == 2
        detail = json.loads(capsys.readouterr().out)["detail"]
        assert "no answer within 120.0s" in detail
        assert "connecting" not in detail

    def test_connect_timeout_reports_the_request_connect_timeout(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = make_host_port_config()
        transport = make_transport(raise_exc=httpx.ConnectTimeout)
        client = HassetteCLIClient(config, json_mode=True, transport=transport)
        with pytest.raises(SystemExit) as exc_info:
            client._send("POST", "/x", timeout=httpx.Timeout(3.0, read=120.0))
        assert exc_info.value.code == 2
        detail = json.loads(capsys.readouterr().out)["detail"]
        assert "after 3.0s connecting to" in detail

    @pytest.mark.parametrize(
        ("exc", "expected"),
        [(httpx.WriteTimeout, "after 7.0s"), (httpx.PoolTimeout, "after 9.0s")],
        ids=["write", "pool"],
    )
    def test_write_and_pool_timeouts_report_their_own_value(
        self, capsys: pytest.CaptureFixture[str], exc: type[httpx.TimeoutException], expected: str
    ) -> None:
        config = make_host_port_config()
        client = HassetteCLIClient(config, json_mode=True, transport=make_transport(raise_exc=exc))
        with pytest.raises(SystemExit) as exc_info:
            client._send("POST", "/x", timeout=httpx.Timeout(3.0, read=120.0, write=7.0, pool=9.0))
        assert exc_info.value.code == 2
        detail = json.loads(capsys.readouterr().out)["detail"]
        assert expected in detail
        assert "connecting" not in detail

    def test_timeout_json_mode_null_status(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = make_host_port_config()
        transport = make_transport(raise_exc=httpx.TimeoutException)
        client = HassetteCLIClient(config, json_mode=True, transport=transport)
        parsed = get_json_error(client, capsys)
        assert parsed["error"] is True
        assert parsed["status"] is None
        assert "detail" in parsed

    def test_connection_refused_json_mode_null_status(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = make_host_port_config()
        transport = make_transport(raise_exc=httpx.ConnectError)
        client = HassetteCLIClient(config, json_mode=True, transport=transport)
        parsed = get_json_error(client, capsys)
        assert parsed["error"] is True
        assert parsed["status"] is None


# App-key URL routing


class TestAppKeyRouting:
    def test_no_app_uses_global_listener_url(self) -> None:
        client, captured_urls = url_capturing_client()
        route_listeners(client, app_key=None)
        assert any(BUS_LISTENERS_ENDPOINT in u for u in captured_urls)

    def test_app_key_uses_per_app_listener_url(self) -> None:
        client, captured_urls = url_capturing_client()
        route_listeners(client, app_key="my_app")
        assert any(APP_LISTENERS_ENDPOINT_TEMPLATE.format(app_key="my_app") in u for u in captured_urls)

    def test_app_key_is_percent_encoded_in_the_per_app_url(self) -> None:
        client, captured_urls = url_capturing_client()
        route_listeners(client, app_key="my app")
        assert any(APP_LISTENERS_ENDPOINT_TEMPLATE.format(app_key="my%20app") in u for u in captured_urls)

    @pytest.mark.parametrize(
        ("instance", "expected"),
        [
            pytest.param(None, "/api/apps/my%20app%2Fx", id="app"),
            pytest.param("a b", "/api/apps/my%20app%2Fx/instances/a%20b", id="instance"),
        ],
    )
    def test_app_route_path_percent_encodes_each_segment(self, instance: str | None, expected: str) -> None:
        assert app_route_path("my app/x", instance) == expected


# --instance flag


class TestInstanceRouting:
    def test_instance_passes_name_as_query_param(self) -> None:
        instances = [
            AppInstance(app_key="my_app", instance_name="default", class_name="MyApp", status=ResourceStatus.RUNNING),
            AppInstance(app_key="my_app", instance_name="office", class_name="MyApp", status=ResourceStatus.RUNNING),
        ]
        client, captured_urls = url_capturing_client(instances)
        route_listeners(client, app_key="my_app", instance="office")
        assert any("instance_name=office" in u for u in captured_urls)

    def test_unknown_instance_name_exits_nonzero(self) -> None:
        instances = [
            AppInstance(app_key="my_app", instance_name="default", class_name="MyApp", status=ResourceStatus.RUNNING),
        ]
        client, _ = url_capturing_client(instances)
        with pytest.raises(SystemExit) as exc_info:
            route_listeners(client, app_key="my_app", instance="nonexistent")
        assert exc_info.value.code != 0
        client2, _ = url_capturing_client(instances)
        with capture_stderr() as buf, pytest.raises(SystemExit):
            route_listeners(client2, app_key="my_app", instance="nonexistent")
        assert "default" in buf.getvalue()

    def test_instance_without_app_exits_nonzero(self) -> None:
        config = make_host_port_config()
        transport = make_transport(200, [])
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        with capture_stderr() as buf, pytest.raises(SystemExit) as exc_info:
            route_listeners(client, app_key=None, instance="office")
        assert exc_info.value.code != 0
        assert "--app" in buf.getvalue()

    def test_stopped_instance_still_resolves_by_name(self) -> None:
        """A configured instance that isn't currently tracked (e.g. independently stopped)
        still appears in the app list's instance list and resolves normally — the CLI does
        not filter by status, so a stopped instance stays addressable by name.
        """
        instances = [
            AppInstance(app_key="my_app", instance_name="default", class_name="MyApp", status=ResourceStatus.RUNNING),
            AppInstance(app_key="my_app", instance_name="office", class_name="MyApp", status=ResourceStatus.STOPPED),
        ]
        client, captured_urls = url_capturing_client(instances)
        route_listeners(client, app_key="my_app", instance="office")
        assert any("instance_name=office" in u for u in captured_urls)


# --debug flag


class TestDebugMode:
    def test_debug_human_mode_shows_url_and_body(self) -> None:
        config = make_host_port_config()
        transport = make_transport(500, {"detail": "Internal server error"})
        client = HassetteCLIClient(config, json_mode=False, debug_mode=True, transport=transport)
        _code, stderr = get_expecting_exit(client, CRASH_ENDPOINT)
        assert "GET" in stderr
        assert CRASH_ENDPOINT in stderr
        assert "Internal server error" in stderr

    def test_debug_json_mode_includes_debug_key(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = make_host_port_config()
        transport = make_transport(500, {"detail": "boom"})
        client = HassetteCLIClient(config, json_mode=True, debug_mode=True, transport=transport)
        parsed = get_json_error(client, capsys, CRASH_ENDPOINT)
        assert parsed["error"] is True
        assert "debug" in parsed
        assert parsed["debug"]["method"] == "GET"
        assert CRASH_ENDPOINT in parsed["debug"]["url"]
        assert "boom" in parsed["debug"]["body"]

    def test_no_debug_human_mode_omits_url(self) -> None:
        config = make_host_port_config()
        transport = make_transport(500, {"detail": "Internal server error"})
        client = HassetteCLIClient(config, json_mode=False, debug_mode=False, transport=transport)
        _code, stderr = get_expecting_exit(client, CRASH_ENDPOINT)
        assert "URL:" not in stderr

    def test_no_debug_json_mode_omits_debug_key(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = make_host_port_config()
        transport = make_transport(500, {"detail": "boom"})
        client = HassetteCLIClient(config, json_mode=True, debug_mode=False, transport=transport)
        parsed = get_json_error(client, capsys, CRASH_ENDPOINT)
        assert "debug" not in parsed

    def test_debug_body_dump_survives_rich_markup_on_an_error_status(self) -> None:
        """A server body carrying Rich markup must not turn an error into a MarkupError.

        The debug dump prints the raw body through the same markup-enabled console as the error
        line above it, so an unescaped closing tag aborts the render and the operator gets a
        traceback in place of both the error and the body they turned --debug on to see.
        """
        config = make_host_port_config()
        transport = make_transport(500, {"detail": "boom [/bold] boom"})
        client = HassetteCLIClient(config, json_mode=False, debug_mode=True, transport=transport)
        _code, stderr = get_expecting_exit(client, CRASH_ENDPOINT)
        assert "[/bold]" in stderr
        assert "Traceback" not in stderr

    def test_debug_body_dump_survives_rich_markup_on_a_malformed_body(self) -> None:
        """Same render path, reached through _handle_malformed_response rather than the HTTP-error one."""
        config = make_host_port_config()
        transport = make_transport(200, {"unexpected": "[/bold] shape"})
        client = HassetteCLIClient(config, json_mode=False, debug_mode=True, transport=transport)
        _code, stderr = get_expecting_exit(client)
        assert "[/bold]" in stderr
        assert "Traceback" not in stderr


# 3xx redirect responses: likely forward-auth login page


class TestRedirectResponse:
    def test_302_mentions_redirect_forward_auth_and_docs(self) -> None:
        config = make_host_port_config()
        transport = make_transport(302, {"detail": "Found"})
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        code, stderr = get_expecting_exit(client)
        assert code == 1
        assert "redirect" in stderr.lower()
        assert "forward-auth" in stderr.lower()
        assert "cli configuration docs" in stderr.lower()

    def test_302_json_mode_mentions_redirect(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = make_host_port_config()
        transport = make_transport(302, {"detail": "Found"})
        client = HassetteCLIClient(config, json_mode=True, transport=transport)
        parsed = get_json_error(client, capsys)
        assert "redirect" in parsed["detail"].lower()


# Full base URL (scheme + path prefix) in error messages


class TestFullBaseUrlInErrorMessages:
    def test_network_error_reports_full_base_url(self, tmp_path: Path) -> None:
        stderr = stderr_for_connect_error(make_cli_config(data_dir=tmp_path, cli_server_url=REMOTE_SERVER_URL))
        assert REMOTE_SERVER_URL in stderr

    def test_http_error_reports_full_base_url(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path, cli_server_url=REMOTE_SERVER_URL)
        transport = make_transport(500, {"detail": "boom"})
        client = HassetteCLIClient(config, json_mode=False, transport=transport)
        _code, stderr = get_expecting_exit(client)
        assert REMOTE_SERVER_URL in stderr


# Target echo: once per invocation on the success path, and unconditionally on HTTP errors


class TestTargetEcho:
    def test_non_loopback_success_shows_target(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path, cli_server_url=REMOTE_SERVER_URL)
        stderr = stderr_for_successful_get(config)
        assert REMOTE_SERVER_URL in stderr

    def test_loopback_success_omits_target(self) -> None:
        config = make_host_port_config()
        stderr = stderr_for_successful_get(config)
        assert stderr == ""

    def test_401_non_loopback_shows_target_without_debug(self, tmp_path: Path) -> None:
        config = make_cli_config(data_dir=tmp_path, cli_server_url=REMOTE_SERVER_URL)
        transport = make_transport(401, {"detail": "Unauthorized"})
        client = HassetteCLIClient(config, json_mode=False, debug_mode=False, transport=transport)
        _code, stderr = get_expecting_exit(client)
        assert REMOTE_SERVER_URL in stderr

    def test_401_non_loopback_json_mode_includes_target(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        config = make_cli_config(data_dir=tmp_path, cli_server_url=REMOTE_SERVER_URL)
        transport = make_transport(401, {"detail": "Unauthorized"})
        client = HassetteCLIClient(config, json_mode=True, debug_mode=False, transport=transport)
        parsed = get_json_error(client, capsys)
        assert parsed["target"] == REMOTE_SERVER_URL

    def test_loopback_401_json_mode_omits_target(self, capsys: pytest.CaptureFixture[str]) -> None:
        config = make_host_port_config()
        transport = make_transport(401, {"detail": "Unauthorized"})
        client = HassetteCLIClient(config, json_mode=True, transport=transport)
        parsed = get_json_error(client, capsys)
        assert "target" not in parsed
