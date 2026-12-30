"""What a config reload adopts, and what it records as waiting for a restart."""

import logging
import os
from pathlib import Path

import pytest

from hassette.config import HassetteConfig
from hassette.config.models import LoggingConfig
from hassette.exceptions import ConfigError

APP = """
[hassette.apps.porch]
filename = "porch.py"
class_name = "Porch"
config = { instance_name = "porch" }
"""


def write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def load(tmp_path: Path, toml: str) -> HassetteConfig:
    write(tmp_path / "hassette.toml", toml)
    return HassetteConfig(environ={}, cwd=tmp_path, config_file=tmp_path / "hassette.toml", env_file=[])


def reload_with(config: HassetteConfig, tmp_path: Path, toml: str) -> None:
    write(tmp_path / "hassette.toml", toml)
    config.reload()


def test_app_config_change_is_adopted(tmp_path: Path) -> None:
    config = load(tmp_path, APP)

    reload_with(config, tmp_path, APP.replace('"porch" }', '"porch", delay = 5 }'))

    assert config.apps.manifests["porch"].app_config == [{"instance_name": "porch", "delay": 5}]
    assert config.state.pending == {}


def test_process_setting_keeps_its_running_value(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    config = load(tmp_path, "[hassette.logging]\nlog_level = 'INFO'\n")

    with caplog.at_level(logging.WARNING):
        reload_with(config, tmp_path, "[hassette.logging]\nlog_level = 'DEBUG'\n")

    assert config.logging.log_level == "INFO"
    assert config.logging.bus_service == "INFO"
    # The per-service levels that default to log_level aren't changes of their own.
    assert list(config.state.pending) == ["logging.log_level"]
    change = config.state.pending["logging.log_level"]
    assert (change.old, change.new) == ("INFO", "DEBUG")
    assert change.source.kind == "config_file"
    assert change.source.name == str(tmp_path / "hassette.toml")
    assert change.changed_at.timestamp() == pytest.approx((tmp_path / "hassette.toml").stat().st_mtime, abs=1)
    assert "logging.log_level" in caplog.text


def test_removed_setting_is_pending_with_default_source(tmp_path: Path) -> None:
    config = load(tmp_path, "[hassette]\nasyncio_debug_mode = true\n")

    reload_with(config, tmp_path, "")

    change = config.state.pending["asyncio_debug_mode"]
    assert (change.old, change.new, change.source.kind) == (True, False, "default")


def test_reverting_a_change_clears_it(tmp_path: Path) -> None:
    config = load(tmp_path, "[hassette]\nbase_url = 'http://a:8123'\n")
    reload_with(config, tmp_path, "[hassette]\nbase_url = 'http://b:8123'\n")

    reload_with(config, tmp_path, "[hassette]\nbase_url = 'http://a:8123'\n")

    assert config.state.pending == {}


def test_unchanged_pending_value_keeps_its_time_and_warns_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config = load(tmp_path, "")
    reload_with(config, tmp_path, "[hassette]\nbase_url = 'http://b:8123'\n")
    first = config.state.pending["base_url"].changed_at
    caplog.clear()

    with caplog.at_level(logging.WARNING):
        reload_with(config, tmp_path, "[hassette]\nbase_url = 'http://b:8123'\n" + APP)

    assert config.state.pending["base_url"].changed_at == first
    assert "need a Hassette restart" not in caplog.text


def test_changed_secret_is_reported_without_its_value(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    config = load(tmp_path, "[hassette]\ntoken = 'old-secret-value'\n")

    with caplog.at_level(logging.WARNING):
        reload_with(config, tmp_path, "[hassette]\ntoken = 'new-secret-value'\n")

    assert config.state.pending["token"].secret
    assert "secret-value" not in caplog.text
    assert "secret-value" not in repr(config.state)


def test_apps_directory_is_app_facing(tmp_path: Path) -> None:
    config = load(tmp_path, "")

    reload_with(config, tmp_path, "[hassette.apps]\ndirectory = 'other'\n")

    assert config.apps.directory == tmp_path / "other"
    assert config.state.pending == {}


@pytest.mark.parametrize(
    ("earlier", "later", "expected"),
    [
        ("[hassette.logging]\nlog_level = 'DEBUG'\n", "[hassette.logging]\nqueue_max = 5\n", "default"),
        ("[hassette.logging]\nlog_level = 'DEBUG'\n", "", "config_file"),
    ],
)
def test_source_follows_table_replacement_between_files(
    tmp_path: Path, earlier: str, later: str, expected: str
) -> None:
    """A later base file replaces whole tables of an earlier one, so the earlier file no longer sets their keys."""
    write(tmp_path / "a.toml", earlier)
    write(tmp_path / "b.toml", later.replace("queue_max", "log_queue_max"))

    config = HassetteConfig(environ={}, cwd=tmp_path, config_file=["a.toml", "b.toml"], env_file=[])

    assert config.state.source_of("logging.log_level").kind == expected


def test_source_of_each_layer(tmp_path: Path) -> None:
    write(tmp_path / "hassette.toml", "[hassette.logging]\nlog_level = 'DEBUG'\n[hassette.web_api]\nport = 1234\n")
    write(tmp_path / "hassette.local.toml", "[hassette.web_api]\nhost = '127.0.0.1'\n")
    write(tmp_path / ".env", "HASSETTE__BASE_URL=http://dotenv:8123\n")

    config = HassetteConfig(
        environ={"HA_TOKEN": "abc"},
        cwd=tmp_path,
        config_file=tmp_path / "hassette.toml",
        env_file=tmp_path / ".env",
        verify_ssl=False,  # pyright: ignore[reportCallIssue]
    )

    source_of = config.state.source_of
    assert source_of("logging.log_level").name == str(tmp_path / "hassette.toml")
    assert source_of("web_api.port").name == str(tmp_path / "hassette.toml")
    assert source_of("web_api.host").name == str(tmp_path / "hassette.local.toml")
    assert source_of("base_url").kind == "env_file"
    assert source_of("token").kind == "env_var"
    assert source_of("verify_ssl").kind == "argument"
    assert source_of("timezone").kind == "default"


def test_source_names_the_variable_and_the_flag(tmp_path: Path) -> None:
    config = HassetteConfig(
        environ={"HA_TOKEN": "abc", "Hassette__Logging__Log_Level": "DEBUG", "HASSETTE__WEB_API": '{"port": 1234}'},
        cwd=tmp_path,
        config_file=[],
        env_file=[],
        cli_flags={"base_url": "--ha-url"},
        base_url="http://flag:8123",  # pyright: ignore[reportCallIssue]
    )

    names = {key: config.state.source_of(key) for key in ("token", "logging.log_level", "web_api.port", "base_url")}

    assert {key: (source.kind, source.name) for key, source in names.items()} == {
        "token": ("env_var", "HA_TOKEN"),
        "logging.log_level": ("env_var", "Hassette__Logging__Log_Level"),
        "web_api.port": ("env_var", "HASSETTE__WEB_API"),
        "base_url": ("cli_flag", "--ha-url"),
    }


def test_removing_an_override_is_timed_at_the_reload(tmp_path: Path) -> None:
    """The value falls back to a file nobody touched, so that file's time would predate the change."""
    base = tmp_path / "hassette.toml"
    write(base, "[hassette]\nbase_url = 'http://base:8123'\n")
    os.utime(base, (1_000_000_000, 1_000_000_000))
    overlay = tmp_path / "hassette.local.toml"
    write(overlay, "[hassette]\nbase_url = 'http://local:8123'\n")
    config = HassetteConfig(environ={}, cwd=tmp_path, config_file=base, env_file=[])

    overlay.unlink()
    config.reload()

    assert config.state.pending["base_url"].changed_at.timestamp() > 1_700_000_000


def test_source_matches_what_pydantic_settings_applied(tmp_path: Path) -> None:
    """An empty path in a file leaves the setting unset, and a model kwarg provides every field it has."""
    write(tmp_path / "hassette.toml", "[hassette]\ndata_dir = ''\n")

    config = HassetteConfig(
        environ={"HASSETTE__LOGGING__LOG_QUEUE_MAX": "5"},
        cwd=tmp_path,
        config_file="hassette.toml",
        env_file=[],
        logging=LoggingConfig(log_level="INFO"),  # pyright: ignore[reportCallIssue]
    )

    assert config.state.source_of("data_dir").kind == "default"
    assert config.logging.log_queue_max != 5
    assert config.state.source_of("logging.log_queue_max").kind == "argument"


@pytest.mark.parametrize(
    ("toml", "expected"),
    [
        ("[hassette\n", "Can't load config file"),
        ("[hassette]\nbogus_setting = 1\n", "bogus_setting"),
        ("[hassette.web_api]\nport = 'nope'\n", "web_api.port"),
    ],
)
def test_rejected_reload_is_recorded_until_one_succeeds(tmp_path: Path, toml: str, expected: str) -> None:
    config = load(tmp_path, "")

    with pytest.raises(ConfigError):
        reload_with(config, tmp_path, toml)

    rejected = config.state.rejected
    assert rejected is not None
    assert expected in rejected.message
    assert rejected.file == tmp_path / "hassette.toml"
    assert rejected.file_saved_at is not None
    assert rejected.file_saved_at.timestamp() == pytest.approx((tmp_path / "hassette.toml").stat().st_mtime, abs=1)

    reload_with(config, tmp_path, "")

    assert config.state.rejected is None


def test_rejection_leaves_out_the_rejected_value(tmp_path: Path) -> None:
    config = load(tmp_path, "")

    with pytest.raises(ConfigError):
        reload_with(config, tmp_path, "[hassette]\ntoken = ['secret-token-value']\n")

    assert config.state.rejected is not None
    assert "secret-token-value" not in config.state.rejected.message


def test_rejection_names_the_file_that_changed(tmp_path: Path) -> None:
    """An invalid value in ``.env`` points at ``.env``, not at the untouched TOML file."""
    write(tmp_path / "hassette.toml", "")
    write(tmp_path / ".env", "")
    for name in ("hassette.toml", ".env"):
        os.utime(tmp_path / name, (1_000_000_000, 1_000_000_000))
    config = HassetteConfig(environ={}, cwd=tmp_path, config_file="hassette.toml", env_file=".env")
    write(tmp_path / ".env", "HASSETTE__TYPO=1\n")

    with pytest.raises(ConfigError):
        config.reload()

    assert config.state.rejected is not None
    assert config.state.rejected.file == tmp_path / ".env"


def test_a_standing_mistake_keeps_its_file_when_another_is_saved(tmp_path: Path) -> None:
    write(tmp_path / "hassette.toml", "")
    write(tmp_path / ".env", "")
    for name in ("hassette.toml", ".env"):
        os.utime(tmp_path / name, (1_000_000_000, 1_000_000_000))
    config = HassetteConfig(environ={}, cwd=tmp_path, config_file="hassette.toml", env_file=".env")
    write(tmp_path / "hassette.toml", "[hassette.web_api]\nport = 'nope'\n")
    with pytest.raises(ConfigError):
        config.reload()

    write(tmp_path / ".env", "HASSETTE__BASE_URL=http://b:8123\n")
    with pytest.raises(ConfigError):
        config.reload()

    assert config.state.rejected is not None
    assert config.state.rejected.file == tmp_path / "hassette.toml"


def test_an_unknown_key_names_its_own_file(tmp_path: Path) -> None:
    write(tmp_path / "hassette.toml", "")
    write(tmp_path / ".env", "")
    config = HassetteConfig(environ={}, cwd=tmp_path, config_file="hassette.toml", env_file=".env")
    write(tmp_path / "hassette.toml", "[hassette]\nbogus_setting = 1\n")
    write(tmp_path / ".env", "")
    later = (tmp_path / "hassette.toml").stat().st_mtime + 60
    os.utime(tmp_path / ".env", (later, later))

    with pytest.raises(ConfigError):
        config.reload()

    assert config.state.rejected is not None
    assert config.state.rejected.file == tmp_path / "hassette.toml"
