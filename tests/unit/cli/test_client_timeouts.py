"""Timeout-message tests for HassetteCLIClient.

Split out of ``test_client.py`` to keep it under the size gate. Covers which timeout value
(connect, read, write, pool) the CLI reports when a request times out.
"""

import json

import httpx2 as httpx
import pytest

from hassette.cli.client import HassetteCLIClient

from .test_client import make_host_port_config, make_transport


class TestTimeoutMessages:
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
