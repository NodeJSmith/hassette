"""Unit tests for ``hassette app reload --all`` and ``--changed``."""

import json
from typing import Any
from unittest.mock import patch

import httpx2 as httpx
import pytest
from hassette_wire import AppReloadResult, InstanceOutcome, ReloadCounts, ReloadResponse

from hassette.cli.client import HassetteCLIClient
from hassette.cli.commands.app import cmd_app_reload, reload_message
from tests.unit.cli.conftest import CLIClientFactory, CommandRunner, MockTransportBuilder, capture_stdout

RELOAD_PATH = "/api/apps/reload"

LIGHTS = AppReloadResult(app_key="lights", action="reload", result="succeeded", outcomes=[])
OLD = AppReloadResult(app_key="old", action="stop", result="succeeded", outcomes=[])
DOOR = AppReloadResult(
    app_key="door",
    action="reload",
    result="failed",
    outcomes=[
        InstanceOutcome(instance_name="back", result="succeeded"),
        InstanceOutcome(instance_name="front", result="failed", reason="no module named notify"),
    ],
)
STUCK = AppReloadResult(
    app_key="stuck",
    action="reload",
    result="refused",
    outcomes=[InstanceOutcome(instance_name="stuck", result="refused", needs_restart=True, reason="needs a restart")],
)

runner = CommandRunner("hassette.cli.commands.app.make_client")


def reload_client(factory: CLIClientFactory, *apps: AppReloadResult) -> HassetteCLIClient:
    """A client whose server answers the reload with ``apps``."""
    results = [app.result for app in apps]
    counts = ReloadCounts(
        succeeded=results.count("succeeded"), failed=results.count("failed"), refused=results.count("refused")
    )
    body = ReloadResponse(apps=list(apps), counts=counts).model_dump(mode="json")
    return factory.build_with_routes([("POST", RELOAD_PATH, 200, body)])


def test_it_says_what_happened_to_how_many_apps(cli_client_factory: CLIClientFactory) -> None:
    output = runner.stdout(reload_client(cli_client_factory, LIGHTS, OLD), cmd_app_reload, all_apps=True, yes=True)

    assert "1 reloaded, 1 stopped" in output


def test_nothing_to_reload_succeeds(cli_client_factory: CLIClientFactory) -> None:
    assert "No apps to reload" in runner.stdout(
        reload_client(cli_client_factory), cmd_app_reload, all_apps=True, yes=True
    )


@pytest.mark.parametrize(
    ("app", "expected"),
    [(DOOR, "door failed: front: no module named notify"), (STUCK, "stuck refused: stuck: needs a restart")],
)
def test_a_failed_or_refused_app_is_named_and_exits_1(
    cli_client_factory: CLIClientFactory, app: AppReloadResult, expected: str
) -> None:
    client = reload_client(cli_client_factory, app, LIGHTS)

    with (
        patch("hassette.cli.commands.app.make_client", return_value=client),
        capture_stdout() as output,
        pytest.raises(SystemExit) as raised,
    ):
        cmd_app_reload(all_apps=True, yes=True)

    assert raised.value.code == 1
    assert expected in " ".join(output.getvalue().split())


def test_a_result_this_cli_does_not_know_is_named_and_exits_1(cli_client_factory: CLIClientFactory) -> None:
    body = ReloadResponse(apps=[LIGHTS], counts=ReloadCounts(succeeded=0, failed=0, refused=0)).model_dump(mode="json")
    body["apps"][0]["result"] = "cancelled"
    client = cli_client_factory.build_with_routes([("POST", RELOAD_PATH, 200, body)])

    with (
        patch("hassette.cli.commands.app.make_client", return_value=client),
        capture_stdout() as output,
        pytest.raises(SystemExit) as raised,
    ):
        cmd_app_reload(all_apps=True, yes=True)

    assert raised.value.code == 1
    assert "Apps: 1 cancelled" in output.getvalue()
    assert "lights cancelled" in output.getvalue()


def test_json_prints_the_whole_response_and_still_exits_1(cli_client_factory: CLIClientFactory) -> None:
    document = runner.json_error(
        reload_client(cli_client_factory, DOOR, LIGHTS), cmd_app_reload, all_apps=True, yes=True
    )

    assert document["counts"] == {"succeeded": 1, "failed": 1, "refused": 0}
    assert document["apps"][0]["outcomes"][1]["reason"] == "no module named notify"


def test_declining_the_prompt_sends_nothing(cli_client_factory: CLIClientFactory) -> None:
    transport = MockTransportBuilder()
    client = cli_client_factory.build(transport.build())

    with patch("builtins.input", return_value="n") as prompt:
        code, _ = runner.usage_error(client, cmd_app_reload, all_apps=True)

    assert code == 0
    prompt.assert_called_once_with("Reload every app? [y/N] ")
    assert transport.captured_paths == []


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({}, "--all to reload every app"),
        ({"all_apps": True, "changed": True}, "not both"),
        ({"key": "lights", "changed": True}, "--changed picks the apps itself"),
        ({"key": "lights", "all_apps": True, "yes": True}, "takes no app key"),
        ({"instance": "front", "all_apps": True, "yes": True}, "takes no app key"),
    ],
)
def test_an_app_key_all_and_changed_exclude_each_other(
    cli_client_factory: CLIClientFactory, kwargs: dict[str, Any], message: str
) -> None:
    code, stderr = runner.usage_error(reload_client(cli_client_factory), cmd_app_reload, **kwargs)

    assert code != 0
    assert message in " ".join(stderr.split())


def test_it_waits_for_the_answer_but_not_for_a_connection(cli_client_factory: CLIClientFactory) -> None:
    client = reload_client(cli_client_factory, LIGHTS)

    with patch.object(client._client, "post", wraps=client._client.post) as post:
        client.post_reload(changed_only=False)

    assert post.call_args.kwargs["timeout"] == httpx.Timeout(client.timeout, read=None)


def test_changed_asks_the_server_for_changed_apps_without_a_prompt(cli_client_factory: CLIClientFactory) -> None:
    client = reload_client(cli_client_factory, LIGHTS)

    with (
        patch.object(client._client, "post", wraps=client._client.post) as post,
        patch("builtins.input") as prompt,
    ):
        output = runner.stdout(client, cmd_app_reload, changed=True)

    prompt.assert_not_called()
    assert json.loads(post.call_args.kwargs["content"]) == {"changed_only": True}
    assert "1 reloaded" in output


def test_changed_says_when_no_app_was_affected(cli_client_factory: CLIClientFactory) -> None:
    assert "No app needed to restart" in runner.stdout(reload_client(cli_client_factory), cmd_app_reload, changed=True)


def test_settings_that_wait_for_a_restart_are_named_instead_of_saying_nothing_happened() -> None:
    result = ReloadResponse(
        apps=[], counts=ReloadCounts(succeeded=0, failed=0, refused=0), settings_needing_restart=["web_api.port"]
    )

    assert reload_message(result, "No app needed to restart") == "Needs a Hassette restart: web_api.port"
