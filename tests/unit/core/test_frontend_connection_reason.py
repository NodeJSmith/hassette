"""The Diagnostics page leaves out the one connection reason that only repeats "not connected"."""

from pathlib import Path

from hassette.core.websocket.reconnect import NOT_CONNECTED_REASON

HEALTH_MODEL = Path(__file__).parents[3] / "frontend/src/components/diagnostics/health-model.ts"


def test_diagnostics_page_uses_the_servers_plain_disconnect_reason() -> None:
    assert f'const PLAIN_DISCONNECT = "{NOT_CONNECTED_REASON}";' in HEALTH_MODEL.read_text()
