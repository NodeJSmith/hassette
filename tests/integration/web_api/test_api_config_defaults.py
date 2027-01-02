"""Integration tests for ``config_defaults`` on GET /api/config."""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from hassette_wire import SettingSource
from httpx2 import AsyncClient
from pydantic import BaseModel, TypeAdapter
from pydantic_core import PydanticUndefined

from hassette.config import HassetteConfig
from hassette.config.defaults import get_defaults_dict
from hassette.config.helpers import get_dev_mode
from hassette.config.models import WebSocketConfig

from .conftest import CONFIG_PATH, get_json


def expected_defaults(model: type[BaseModel]) -> dict[str, object]:
    """Build the expected ``config_defaults`` from a model's fields, independently of its JSON schema."""
    expected: dict[str, object] = {}
    for name, field in model.model_fields.items():
        if field.default is not PydanticUndefined:
            adapter = TypeAdapter(field.annotation)  # pyright: ignore[reportArgumentType] — a model field always has one
            expected[name] = adapter.dump_python(field.default, mode="json")
        elif isinstance(field.annotation, type) and issubclass(field.annotation, BaseModel):
            expected[name] = expected_defaults(field.annotation)
    return expected


@pytest.mark.parametrize("dev_mode", [False, True])
async def test_config_defaults_match_what_an_unset_setting_gets(
    client: AsyncClient, mock_hassette: MagicMock, dev_mode: bool
) -> None:
    """The model's defaults, with the running mode's dev or production ones on top."""
    mock_hassette.config.dev_mode = dev_mode

    config_defaults = (await get_json(client, CONFIG_PATH))["config_defaults"]

    expected: dict[str, Any] = expected_defaults(HassetteConfig)
    for key, value in get_defaults_dict(dev=dev_mode).items():
        expected[key] = {**expected.get(key, {}), **value} if isinstance(value, dict) else value
    expected["dev_mode"] = get_dev_mode()  # it picks the mode, so it doesn't follow the running one
    assert config_defaults == expected
    assert "port" in config_defaults["web_api"]


async def test_a_group_with_another_override_falls_back_to_the_model_default(
    client: AsyncClient, mock_hassette: MagicMock
) -> None:
    """Setting anything in a group drops that group's mode defaults for the rest of it."""
    mock_hassette.config.dev_mode = True
    source = SettingSource(kind="config_file", name="/config/hassette.toml")
    sources = {"websocket.heartbeat_interval_seconds": source}

    with patch.object(mock_hassette.config.state, "setting_sources", return_value=sources):
        defaults = (await get_json(client, CONFIG_PATH))["config_defaults"]["websocket"]

    mode = get_defaults_dict(dev=True)["websocket"]
    model = expected_defaults(WebSocketConfig)
    assert defaults["heartbeat_interval_seconds"] == mode["heartbeat_interval_seconds"]
    assert defaults["connection_timeout_seconds"] == model["connection_timeout_seconds"]
