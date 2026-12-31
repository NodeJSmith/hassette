"""`hassette timeline`: the range it asks for, the order it prints in, and the notes under the table."""

import pytest
from hassette_wire import TimelineResponse, TimelineSessionEnd, TimelineSessionStart

from hassette.cli.client import HassetteCLIClient
from hassette.cli.commands.timeline import cmd_timeline

from .conftest import CLIClientFactory, CommandRunner, GetSpy

runner = CommandRunner("hassette.cli.commands.timeline.make_client")

NOW = 1_700_000_000.0


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hassette.cli.commands.timeline.now_epoch", lambda: NOW)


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
    body = response(entries=entries, next_cursor="more", losses=[{"name": "Runs not saved", "count": 2}])
    client = client_answering(cli_client_factory, body)

    stdout, stderr = (runner.stdout(client, cmd_timeline), runner.stderr(client, cmd_timeline))

    assert stdout.index("session_end") < stdout.index("session_start")
    notes = " ".join(stderr.split())
    assert "Older rows in this range were left out" in notes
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
