"""Where an app instance's settings came from, and what the web API serves about them."""

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hassette_wire import SettingSource
from pydantic import AliasChoices, AliasPath, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from hassette.app.app_config import AppConfig
from hassette.app.config_sources import app_setting_sources, env_snapshot
from hassette.web.config_view import MASK_SENTINEL, app_instance_settings, mask_setting_values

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
    assert (sources["room"].kind, sources["room"].name) == ("env_file", str(tmp_path / ".env"))
    assert sources["log_level"].kind == "default"


def test_a_variable_that_is_not_the_field_s_json_reads_as_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass compares these values on every refresh, so one app's bad variable must not end it for the others."""

    class ListConfig(AppConfig):
        rooms: list[str] = Field(default_factory=list)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ROOMS", "not json")
    assert env_snapshot(ListConfig, {}) is None
    monkeypatch.setenv("ROOMS", '["porch"]')
    assert env_snapshot(ListConfig, {}) == {"rooms": {"rooms": ["porch"]}}


def test_a_field_read_through_an_alias_path_is_compared_too(monkeypatch: pytest.MonkeyPatch) -> None:
    class HostConfig(AppConfig):
        host: str = Field(default="", validation_alias=AliasPath("probe_hosts", 0))

    monkeypatch.setenv("PROBE_HOSTS", '["h1"]')
    before = env_snapshot(HostConfig, {})
    monkeypatch.setenv("PROBE_HOSTS", '["h2"]')
    assert before != env_snapshot(HostConfig, {})


def test_an_aliased_field_is_compared_by_its_alias(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The field isn't read by its own name, so that line in ``.env`` is only an extra."""

    class KeyConfig(AppConfig):
        model_config = SettingsConfigDict(env_file=".env")

        door_code: str = Field(default="", validation_alias="FRONT_DOOR")

    def snapshot(text: str) -> object:
        (tmp_path / ".env").write_text(text, encoding="utf-8")
        return env_snapshot(KeyConfig, {})

    monkeypatch.chdir(tmp_path)
    before = snapshot("door_code=unused\nFRONT_DOOR=first\n")
    assert before != snapshot("door_code=unused\nFRONT_DOOR=second\n")
    assert before == snapshot("door_code=changed\nFRONT_DOOR=first\n")


def test_an_entry_under_any_alias_overrides_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    class ChoiceConfig(AppConfig):
        room: str = Field(default="", validation_alias=AliasChoices("main_room", "other_room"))

    monkeypatch.setenv("MAIN_ROOM", "first")
    before = env_snapshot(ChoiceConfig, {"other_room": "entry"})
    monkeypatch.setenv("MAIN_ROOM", "second")
    assert before == env_snapshot(ChoiceConfig, {"other_room": "entry"})


def test_a_class_that_ranks_the_environment_first_is_compared_that_way(monkeypatch: pytest.MonkeyPatch) -> None:
    class EnvFirstConfig(AppConfig):
        room: str = ""

        @classmethod
        def settings_customise_sources(cls, settings_cls: type[BaseSettings], *sources: Any, **named: Any) -> Any:
            init, *rest = super().settings_customise_sources(settings_cls, *sources, **named)
            return (*rest, init)

    monkeypatch.setenv("ROOM", "first")
    before = env_snapshot(EnvFirstConfig, {"room": "entry"})
    monkeypatch.setenv("ROOM", "second")
    assert before != env_snapshot(EnvFirstConfig, {"room": "entry"})


def test_a_path_that_leads_nowhere_does_not_hide_the_field_s_own_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pydantic falls through to the next spelling, so a change there counts."""

    class ServerConfig(AppConfig):
        model_config = SettingsConfigDict(validate_by_name=True, env_file=".env")

        address: str = Field(default="", validation_alias=AliasPath("server", "host"))

    def snapshot(text: str) -> object:
        (tmp_path / ".env").write_text(text, encoding="utf-8")
        return env_snapshot(ServerConfig, {"server": {"port": 1}})

    monkeypatch.chdir(tmp_path)
    assert snapshot("address=first") != snapshot("address=second")


def test_a_table_key_the_entry_sets_is_not_compared(monkeypatch: pytest.MonkeyPatch) -> None:
    class OptionsConfig(AppConfig):
        options: dict[str, str] = Field(default_factory=dict)

    def snapshot(options: str) -> object:
        monkeypatch.setenv("OPTIONS", options)
        return env_snapshot(OptionsConfig, {"options": {"host": "entry"}})

    before = snapshot('{"host": "first", "port": "1"}')
    assert before == snapshot('{"host": "second", "port": "1"}')
    assert before != snapshot('{"host": "first", "port": "2"}')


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


class AliasedConfig(AppConfig):
    model_config = SettingsConfigDict(env_prefix="light_")

    api_key: SecretStr = Field(default=SecretStr(""), alias="apiKey")
    other_key: SecretStr = Field(default=SecretStr(""), validation_alias=AliasChoices("k_a", "k_b"))
    user: str = "nobody"
    room: str = Field(default="hall", validation_alias=AliasChoices("room_a", "room_b"))


@pytest.mark.parametrize("key", ["apiKey", "api_key", "k_a", "k_b", "other_key"])
def test_a_secret_is_masked_however_the_entry_spells_it(key: str) -> None:
    assert mask_setting_values(AliasedConfig, {key: "secret-value"}) == {key: MASK_SENTINEL}


def test_the_variable_named_is_the_one_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """A field without an alias is read with the class's prefix, so a shell's ``USER`` isn't its variable."""
    monkeypatch.setenv("USER", "shell-user")
    monkeypatch.setenv("LIGHT_USER", "bob")
    monkeypatch.setenv("ROOM_B", "porch")
    config = AliasedConfig.model_validate({})

    sources = app_setting_sources(config, {}, lambda _: ENTRY_SOURCE, dict(os.environ))

    assert (config.user, sources["user"].name) == ("bob", "LIGHT_USER")
    assert (config.room, sources["room"].name) == ("porch", "ROOM_B")


def test_a_copied_value_is_named_by_the_file_that_holds_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Startup copies ``.env`` files into the environment in no set order, so the value says which one won."""
    first, second = tmp_path / "first.env", tmp_path / "second.env"
    first.write_text("LIGHT_ROOM=porch\n", encoding="utf-8")
    second.write_text("LIGHT_ROOM=attic\n", encoding="utf-8")
    monkeypatch.setenv("LIGHT_ROOM", "porch")

    class TwoFileConfig(AppConfig):
        model_config = SettingsConfigDict(env_prefix="light_", env_file=(str(first), str(second)))

        room: str = "hall"

    config = TwoFileConfig.model_validate({})

    assert app_setting_sources(config, {}, lambda _: ENTRY_SOURCE, {})["room"].name == str(first)
