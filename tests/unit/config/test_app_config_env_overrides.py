"""``HASSETTE__APPS__<KEY>__CONFIG__<FIELD>`` overrides one table, and is refused on an app with instance blocks."""

from pathlib import Path

import pytest

from hassette import HassetteConfig
from hassette.exceptions import ConfigError

ENTRY = """
[hassette.apps.presence]
filename = "presence.py"
class_name = "Presence"
"""
TWO_BLOCKS = f"""{ENTRY}
[[hassette.apps.presence.config]]
instance_name = "one"
motion_sensor = "s1"

[[hassette.apps.presence.config]]
instance_name = "two"
motion_sensor = "s2"
"""
ONE_TABLE = f"""{ENTRY}
[hassette.apps.presence.config]
instance_name = "one"
motion_sensor = "s1"
"""
FIELD_VAR = "HASSETTE__APPS__PRESENCE__CONFIG__MOTION_SENSOR"


def load(
    tmp_path: Path, toml: str, *, env: dict[str, str] | None = None, dotenv: str = "", strict_inputs: bool = True
) -> HassetteConfig:
    (tmp_path / "hassette.toml").write_text(toml, encoding="utf-8")
    (tmp_path / ".env").write_text(dotenv, encoding="utf-8")
    environ = {"HASSETTE__CONFIG_DIR": str(tmp_path), **(env or {})}
    return HassetteConfig(environ=environ, strict_inputs=strict_inputs)


@pytest.mark.parametrize(
    ("env", "name"),
    [
        pytest.param({FIELD_VAR: "s9"}, FIELD_VAR, id="one-field"),
        pytest.param({FIELD_VAR.lower(): "s9"}, FIELD_VAR.lower(), id="lowercase-name"),
        pytest.param(
            {"HASSETTE__APPS__PRESENCE__CONFIG__INSTANCE_NAME": "one"},
            "HASSETTE__APPS__PRESENCE__CONFIG__INSTANCE_NAME",
            id="instance-name",
        ),
        pytest.param(
            {"HASSETTE__APPS__PRESENCE": '{"config": {"motion_sensor": "s9"}}'},
            "HASSETTE__APPS__PRESENCE",
            id="whole-app-as-json",
        ),
    ],
)
def test_env_override_on_instance_blocks_is_refused(tmp_path: Path, env: dict[str, str], name: str) -> None:
    with pytest.raises(ConfigError) as exc_info:
        load(tmp_path, TWO_BLOCKS, env=env)

    message = str(exc_info.value)
    assert f"{name} (from environment)" in message
    assert "[[hassette.apps.presence.config]]" in message


def test_error_names_the_dotenv_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc_info:
        load(tmp_path, TWO_BLOCKS, dotenv=f"{FIELD_VAR}=s9\n")

    assert f"{FIELD_VAR} (from {tmp_path / '.env'})" in str(exc_info.value)


def test_blocks_set_only_by_the_local_overlay_are_seen(tmp_path: Path) -> None:
    (tmp_path / "hassette.local.toml").write_text(TWO_BLOCKS, encoding="utf-8")

    with pytest.raises(ConfigError, match=FIELD_VAR):
        load(tmp_path, ENTRY, env={FIELD_VAR: "s9"})


def test_field_override_on_a_single_table_applies(tmp_path: Path) -> None:
    config = load(tmp_path, ONE_TABLE, env={FIELD_VAR: "s9"})

    assert config.apps.apps["presence"]["config"] == {"instance_name": "one", "motion_sensor": "s9"}


def test_registration_field_override_keeps_the_blocks(tmp_path: Path) -> None:
    config = load(tmp_path, TWO_BLOCKS, env={"HASSETTE__APPS__PRESENCE__ENABLED": "false"})

    assert [block["instance_name"] for block in config.apps.apps["presence"]["config"]] == ["one", "two"]


def test_cli_client_load_is_not_stopped(tmp_path: Path) -> None:
    """A client command such as ``hassette status`` runs with ``strict_inputs=False`` and never loads the apps."""
    load(tmp_path, TWO_BLOCKS, env={FIELD_VAR: "s9"}, strict_inputs=False)
