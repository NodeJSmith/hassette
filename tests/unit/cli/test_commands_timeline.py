"""`hassette timeline`: the range it asks for, the order it prints in, and the notes under the table."""

import httpx2 as httpx
import pytest
from hassette_wire import TimelineResponse, TimelineSessionEnd, TimelineSessionStart

from hassette.cli.client import HassetteCLIClient
from hassette.cli.commands.timeline import TIMELINE_ROW_CEILING, cmd_timeline
from hassette.cli.formatters import fmt_date_clock
from hassette.schemas.query_constants import MAX_QUERY_LIMIT
from tests.support.web_telemetry_helpers import make_execution

from .conftest import CLIClientFactory, CommandRunner, GetSpy

runner = CommandRunner("hassette.cli.commands.timeline.make_client")

NOW = 1_700_000_000.0


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hassette.cli.commands.timeline.now_epoch", lambda: NOW)
    monkeypatch.setattr("hassette.cli.types.now_epoch", lambda: NOW)


def response(**overrides: object) -> dict:
    model = TimelineResponse.model_validate(
        {"entries": [], "losses": [], "heartbeat_interval_seconds": 30.0, **overrides}
    )
    return model.model_dump(mode="json")


def client_answering(factory: CLIClientFactory, body: dict | None = None) -> HassetteCLIClient:
    return factory.build_with_routes([] if body is None else [("GET", "/api/timeline", 200, body)])


def test_around_asks_for_the_window_either_side(cli_client_factory: CLIClientFactory) -> None:
    client = client_answering(cli_client_factory, response())

    spy: GetSpy = runner.spy(client, cmd_timeline, around=1000.0, window=60)

    assert spy.params_for("timeline") == {"since": 940.0, "until": 1060.0, "limit": 500}


def test_without_around_looks_back_from_now(cli_client_factory: CLIClientFactory) -> None:
    client = client_answering(cli_client_factory, response())

    spy = runner.spy(client, cmd_timeline)

    assert spy.params_for("timeline") == {"since": NOW - 900, "limit": 500}


def test_prints_oldest_first_with_notes(cli_client_factory: CLIClientFactory) -> None:
    entries = [
        TimelineSessionStart(
            ts=200.0, session_id=2, previous_stopped_at=100.0, previous_end="unclean", down_seconds=100.0
        ),
        TimelineSessionEnd(ts=100.0, session_id=1, end="unclean"),
    ]
    body = response(entries=entries, losses=[{"name": "Runs not saved", "count": 2}])
    client = client_answering(cli_client_factory, body)

    stdout, stderr = (runner.stdout(client, cmd_timeline), runner.stderr(client, cmd_timeline))

    assert stdout.index("session_end") < stdout.index("session_start")
    notes = " ".join(stderr.split())
    assert "The crash came up to 30s later" in notes
    assert "Runs not saved: 2" in notes


def test_says_when_losses_could_not_be_checked(cli_client_factory: CLIClientFactory) -> None:
    client = client_answering(cli_client_factory, response(losses=None))
    assert "couldn't check whether any history was lost" in " ".join(runner.stderr(client, cmd_timeline).split())


def test_says_when_the_size_limit_removed_history(cli_client_factory: CLIClientFactory) -> None:
    client = client_answering(cli_client_factory, response(removed_before=100.0))
    assert "was removed to stay under the size limit" in " ".join(runner.stderr(client, cmd_timeline).split())


def test_instance_without_app_is_a_usage_error(cli_client_factory: CLIClientFactory) -> None:
    client = client_answering(cli_client_factory)

    code, stderr = runner.usage_error(client, cmd_timeline, instance="main")

    assert code != 0
    assert "--instance requires --app" in stderr


def test_a_newer_servers_entry_types_are_left_out(cli_client_factory: CLIClientFactory) -> None:
    body = response()
    known = {"type": "session_end", "ts": 2.0, "session_id": 1, "end": "clean"}
    body["entries"] = [{"type": "something_new", "ts": 1.0}, known]
    client = client_answering(cli_client_factory, body)

    stdout = runner.stdout(client, cmd_timeline)

    assert "Hassette stopped" in stdout
    assert "something_new" not in stdout


def run_row(**execution: object) -> dict:
    return {
        "type": "run",
        "ts": 1.0,
        "app_key": "porch",
        "instance_name": "main",
        "run": {
            "execution": {**make_execution(execution_id="run-1").model_dump(mode="json"), **execution},
            "handler": {
                "kind": "handler",
                "id": 1,
                "name": "on_motion",
                "handler_method": "Porch.on_motion",
                "instance_name": "main",
            },
            "calls": [],
            "call_count": 0,
        },
    }


@pytest.mark.parametrize(
    ("execution", "shown"),
    [
        ({"status": "error", "error_type": "ValueError"}, True),
        ({"status": "timed_out"}, True),
        ({"status": "success", "refused_call_count": 1}, True),
        ({"status": "success"}, False),
    ],
)
def test_a_run_with_a_problem_ends_with_its_id(
    cli_client_factory: CLIClientFactory, execution: dict[str, object], shown: bool
) -> None:
    client = client_answering(cli_client_factory, response(entries=[run_row(**execution)]))

    assert ("execution run-1" in runner.stdout(client, cmd_timeline)) is shown


class PagedServer:
    """Answers ``/api/timeline`` newest first from ``total`` rows, one per second up to ``ts=total``."""

    def __init__(self, total: int) -> None:
        self.total = total
        self.limits: list[int] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        limit = int(request.url.params["limit"])
        self.limits.append(limit)
        newest = int(request.url.params.get("cursor", self.total))
        oldest = max(newest - limit, 0)
        rows = [{"type": "session_end", "ts": ts, "session_id": ts, "end": "clean"} for ts in range(newest, oldest, -1)]
        return httpx.Response(200, json=response(entries=rows, next_cursor=str(oldest) if oldest else None))


def test_reads_every_page_of_the_window(cli_client_factory: CLIClientFactory) -> None:
    server = PagedServer(MAX_QUERY_LIMIT * 2 + 1)
    client = cli_client_factory.build(httpx.MockTransport(server))

    document = runner.json_output(client, cmd_timeline, around=500.0)

    assert [entry["ts"] for entry in document["entries"]] == list(range(server.total, 0, -1))
    assert document["next_cursor"] is None
    assert len(server.limits) == 3
    assert "left out" not in runner.stderr(client, cmd_timeline, around=500.0)


def test_says_where_the_list_starts_when_it_stops_at_the_ceiling(cli_client_factory: CLIClientFactory) -> None:
    server = PagedServer(TIMELINE_ROW_CEILING + 10)
    client = cli_client_factory.build(httpx.MockTransport(server))

    notes = " ".join(runner.stderr(client, cmd_timeline).split())

    assert sum(server.limits) == TIMELINE_ROW_CEILING
    assert f"Rows before {fmt_date_clock(11)} were left out. Narrow --window or filter with --app." in notes


def test_doesnt_suggest_a_filter_already_in_use(cli_client_factory: CLIClientFactory) -> None:
    client = cli_client_factory.build(httpx.MockTransport(PagedServer(TIMELINE_ROW_CEILING + 10)))

    notes = " ".join(runner.stderr(client, cmd_timeline, app="porch").split())

    assert "were left out. Narrow --window." in notes


def test_limit_caps_the_rows_across_pages(cli_client_factory: CLIClientFactory) -> None:
    server = PagedServer(2000)
    client = cli_client_factory.build(httpx.MockTransport(server))

    notes = " ".join(runner.stderr(client, cmd_timeline, limit=MAX_QUERY_LIMIT + 100).split())

    assert server.limits == [MAX_QUERY_LIMIT, 100]
    assert f"Rows before {fmt_date_clock(2000 - 599)} were left out. Raise --limit, narrow --window" in notes
