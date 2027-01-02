"""POST /api/apps/reload: the status, body and error codes of a reload of all or changed apps."""

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from hassette.exceptions import AppActionsClosedError, AppBootstrapNotReleasedError, ReloadConfigInvalidError
from hassette.schemas.app_outcomes import AppReload, InstanceOutcome, OutcomeResult

if TYPE_CHECKING:
    from httpx2 import AsyncClient

RELOAD_PATH = "/api/apps/reload"

OK = InstanceOutcome("one", OutcomeResult.SUCCEEDED)
FAILED = InstanceOutcome("two", OutcomeResult.FAILED, reason="boom")
REFUSED = InstanceOutcome("three", OutcomeResult.REFUSED, needs_restart=True, reason="needs a restart")


async def test_it_answers_200_with_each_apps_worst_result_when_some_failed(
    client: "AsyncClient", mock_hassette: MagicMock
) -> None:
    mock_hassette.app_handler.reload_all = AsyncMock(
        return_value=(
            AppReload("bad", "reload", (OK, REFUSED, FAILED)),
            AppReload("gone", "stop", (OK,)),
            AppReload("stuck", "reload", (REFUSED, OK)),
        )
    )

    response = await client.post(RELOAD_PATH)

    assert response.status_code == 200
    body = response.json()
    assert body["counts"] == {"succeeded": 1, "failed": 1, "refused": 1}
    assert [(app["app_key"], app["action"], app["result"]) for app in body["apps"]] == [
        ("bad", "reload", "failed"),
        ("gone", "stop", "succeeded"),
        ("stuck", "reload", "refused"),
    ]
    assert [outcome["reason"] for outcome in body["apps"][0]["outcomes"]] == [None, "needs a restart", "boom"]


async def test_no_apps_is_an_empty_result(client: "AsyncClient", mock_hassette: MagicMock) -> None:
    mock_hassette.app_handler.reload_all = AsyncMock(return_value=())

    response = await client.post(RELOAD_PATH)

    assert response.json() == {
        "apps": [],
        "counts": {"succeeded": 0, "failed": 0, "refused": 0},
        "settings_needing_restart": [],
    }


async def test_it_names_the_settings_that_wait_for_a_restart(client: "AsyncClient", mock_hassette: MagicMock) -> None:
    mock_hassette.app_handler.reload_all = AsyncMock(return_value=())
    pending = {"web_api.port": MagicMock(), "logging.log_level": MagicMock()}

    with patch.object(mock_hassette.config.state, "pending", pending):
        response = await client.post(RELOAD_PATH)

    assert response.json()["settings_needing_restart"] == ["logging.log_level", "web_api.port"]


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (AppBootstrapNotReleasedError("not released"), 409, "bootstrap_not_released"),
        (ReloadConfigInvalidError("The configuration is invalid: token: bad"), 409, "reload_config_invalid"),
        (AppActionsClosedError("Hassette is shutting down"), 500, "internal_error"),
    ],
)
async def test_a_reload_that_did_not_run_is_a_problem(
    client: "AsyncClient", mock_hassette: MagicMock, error: Exception, status: int, code: str
) -> None:
    mock_hassette.app_handler.reload_all = AsyncMock(side_effect=error)

    response = await client.post(RELOAD_PATH)

    assert response.status_code == status
    assert response.json()["code"] == code


@pytest.mark.parametrize(
    ("body", "called", "not_called"),
    [
        (None, "reload_all", "reload_changed"),
        ({}, "reload_all", "reload_changed"),
        ({"changed_only": False}, "reload_all", "reload_changed"),
        ({"changed_only": True}, "reload_changed", "reload_all"),
    ],
)
async def test_the_body_picks_all_or_changed_apps(
    client: "AsyncClient", mock_hassette: MagicMock, body: dict[str, bool] | None, called: str, not_called: str
) -> None:
    response = await client.post(RELOAD_PATH, json=body)

    assert response.status_code == 200
    getattr(mock_hassette.app_handler, called).assert_awaited_once_with()
    getattr(mock_hassette.app_handler, not_called).assert_not_awaited()


async def test_a_misspelled_field_is_refused_instead_of_reloading_every_app(
    client: "AsyncClient", mock_hassette: MagicMock
) -> None:
    response = await client.post(RELOAD_PATH, json={"changed": True})

    assert response.status_code == 422
    mock_hassette.app_handler.reload_all.assert_not_awaited()
