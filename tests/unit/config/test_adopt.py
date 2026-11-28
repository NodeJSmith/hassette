import logging
from pathlib import Path

import pytest

from hassette import HassetteConfig

APP_A = '[apps.kitchen]\nfilename = "kitchen.py"\nclass_name = "Kitchen"\nconfig = {instance_name = "kitchen"}\n'
APP_B = '[apps.porch]\nfilename = "porch.py"\nclass_name = "Porch"\nconfig = {instance_name = "porch"}\n'


@pytest.fixture
def cfg(tmp_path: Path) -> Path:
    path = tmp_path / "cfg"
    path.mkdir()
    return path


def write_toml(cfg: Path, text: str) -> None:
    (cfg / "hassette.toml").write_text(text, encoding="utf-8")


def adopt_reload(config: HassetteConfig) -> None:
    config.adopt(config.build_reload_candidate())


def test_adopts_app_manifests_and_keeps_process_settings(cfg: Path) -> None:
    write_toml(cfg, f"base_url = 'http://a:8123'\n[logging]\napps = 'INFO'\n[web_api]\nport = 8100\n{APP_A}")
    live = HassetteConfig(environ={"HASSETTE__CONFIG_DIR": str(cfg)})
    live.set_validated_app_manifests()
    assert set(live.apps.manifests) == {"kitchen"}

    write_toml(cfg, f"base_url = 'http://b:8123'\n[logging]\napps = 'DEBUG'\n[web_api]\nport = 8200\n{APP_B}")
    adopt_reload(live)

    assert set(live.apps.manifests) == {"porch"}
    assert live.logging.apps == "INFO"
    assert live.web_api.port == 8100
    assert live.base_url == "http://a:8123"


def test_adopts_only_apps_filter(cfg: Path) -> None:
    write_toml(cfg, "")
    live = HassetteConfig(environ={"HASSETTE__CONFIG_DIR": str(cfg)})
    assert live.only_apps == ()

    write_toml(cfg, 'only_apps = ["porch"]\n')
    adopt_reload(live)

    assert live.only_apps == ("porch",)
    assert "only_apps" in live.model_fields_set


def test_keeps_init_kwargs_and_load_inputs(cfg: Path) -> None:
    write_toml(cfg, "")
    live = HassetteConfig(environ={"HASSETTE__CONFIG_DIR": str(cfg)}, only_apps=("kitchen",))
    inputs = live._load_inputs

    adopt_reload(live)

    assert live.only_apps == ("kitchen",)
    assert live._load_inputs is inputs


def test_logs_names_not_values_of_settings_that_need_a_restart(cfg: Path, caplog: pytest.LogCaptureFixture) -> None:
    write_toml(cfg, "base_url = 'http://a:8123'\n")
    live = HassetteConfig(environ={"HASSETTE__CONFIG_DIR": str(cfg)})
    write_toml(cfg, "base_url = 'http://secret-host:8123'\n")

    with caplog.at_level(logging.INFO, logger="hassette.config.config"):
        adopt_reload(live)

    assert "need a Hassette restart" in caplog.text
    assert "base_url" in caplog.text
    assert "secret-host" not in caplog.text


def test_unchanged_process_settings_log_nothing(cfg: Path, caplog: pytest.LogCaptureFixture) -> None:
    write_toml(cfg, APP_A)
    live = HassetteConfig(environ={"HASSETTE__CONFIG_DIR": str(cfg)})
    write_toml(cfg, APP_B)

    with caplog.at_level(logging.INFO, logger="hassette.config.config"):
        adopt_reload(live)

    assert "restart" not in caplog.text
