"""Where an app instance's settings came from, and what the web API serves about them."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from hassette_wire import SettingSource
from pydantic import Field, SecretStr
from pydantic_settings import SettingsConfigDict

from hassette.app.app_config import AppConfig
from hassette.app.config_sources import app_setting_sources
from hassette.web.config_view import MASK_SENTINEL, app_instance_settings

ENTRY_SOURCE = SettingSource(kind="config_file", name="/config/hassette.toml")


class LightConfig(AppConfig):
    model_config = SettingsConfigDict(env_prefix="light_", env_file=".env")

    delay: int = 1
    brightness: int = 50
    room: str = "hall"
    api_key: SecretStr | None = None
    token: SecretStr | None = Field(default=None, validation_alias="light_service_token")


def build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: dict, dotenv: str = "") -> LightConfig:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(dotenv, encoding="utf-8")
    config = LightConfig.model_validate(entry)
    config._setting_sources = app_setting_sources(config, entry, lambda _: ENTRY_SOURCE, {})
    return config


def test_each_setting_names_its_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIGHT_BRIGHTNESS", "80")

    config = build(tmp_path, monkeypatch, {"instance_name": "porch", "delay": 5}, dotenv="LIGHT_ROOM=porch\n")

    sources = config._setting_sources
    assert sources["delay"] == ENTRY_SOURCE
    assert (sources["brightness"].kind, sources["brightness"].name) == ("env_var", "LIGHT_BRIGHTNESS")
    assert (sources["room"].kind, sources["room"].name) == ("env_file", ".env")
    assert sources["log_level"].kind == "default"


def test_a_dotenv_value_copied_into_the_environment_is_named_by_its_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hassette loads ``.env`` into ``os.environ`` at startup, which would otherwise read as an environment variable."""
    monkeypatch.setenv("LIGHT_ROOM", "porch")

    config = build(tmp_path, monkeypatch, {"instance_name": "porch"}, dotenv="LIGHT_ROOM=porch\n")

    assert config._setting_sources["room"].kind == "env_file"


def test_served_settings_include_defaults_and_mask_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unrelated ``.env`` entries, which pydantic-settings keeps on the config, are never served."""
    config = build(
        tmp_path,
        monkeypatch,
        {"instance_name": "porch", "api_key": "secret-api-key"},
        dotenv="light_service_token=secret-token\nSOMEONE_ELSES_PASSWORD=secret-password\n",
    )

    settings = app_instance_settings(LightConfig, SimpleNamespace(app_config=config))  # pyright: ignore[reportArgumentType]

    assert settings.complete
    assert settings.values["delay"] == 1
    assert settings.values["api_key"] == MASK_SENTINEL
    assert settings.values["token"] == MASK_SENTINEL
    assert settings.sources["token"].kind == "env_file"
    assert "secret-" not in settings.model_dump_json()
