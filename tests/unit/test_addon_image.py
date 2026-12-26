"""Tests for the Home Assistant add-on image's Dockerfile and glue (docker/addon/)."""

import os
import re
import shlex
from pathlib import Path, PurePosixPath

import pytest

from hassette.config.config import HassetteConfig

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = REPO_ROOT / "Dockerfile"
ADDON_DOCKERFILE = REPO_ROOT / "docker" / "addon" / "Dockerfile"
ADDON_RUN_SH = REPO_ROOT / "docker" / "addon" / "run.sh"
ADDON_BACKUP_PRE_SH = REPO_ROOT / "docker" / "addon" / "backup_pre.sh"
DOCKER_START_SH = REPO_ROOT / "scripts" / "docker_start.sh"

# run.sh's unconditional hassette settings: literal single-line exports at the start of a line. The value is
# shell-quoted, so shlex.split recovers it as the shell would.
HASSETTE_EXPORT = re.compile(r"^export (HASSETTE__\w+)=(.+)$", re.MULTILINE)
UV_TIMEOUT_CONSTANT = re.compile(r"^(UV_\w+_TIMEOUT_SECS)=(\d+)$", re.MULTILINE)
# Every uv step goes through one of these, with its timeout as the first argument.
UV_STEP_CALL = re.compile(r"^\s*(?:run_uv_install|run_uv_pip_install_guarded) (\S+)", re.MULTILINE)
# Each uv step can wait out its timeout twice: online, then again on the add-on's --offline retry.
ATTEMPTS_PER_UV_STEP = 2
# Room for hassette to start serving once the installs are done.
STARTUP_ALLOWANCE_SECS = 60
BANNER_RULE = "─" * 57
BANNER_TITLE = "HASSETTE CAN'T START: "
# Where Supervisor mounts the add-on config folder (hassette-addon's config.yaml, `map: app_config`).
CONFIG_FOLDER = "/config"


def start_period_seconds() -> int:
    match = re.search(r"--start-period=(\d+)([smh])", ADDON_DOCKERFILE.read_text(encoding="utf-8"))
    assert match is not None, "docker/addon/Dockerfile has no HEALTHCHECK --start-period"
    return int(match.group(1)) * {"s": 1, "m": 60, "h": 3600}[match.group(2)]


def test_start_period_outlasts_the_slowest_start() -> None:
    """Supervisor marks the add-on failed if the healthcheck fails after the start period, so the slowest start
    must fit inside it: every uv step timing out online and offline, then hassette's own startup (D14).
    """
    timeouts = [int(seconds) for _, seconds in UV_TIMEOUT_CONSTANT.findall(DOCKER_START_SH.read_text(encoding="utf-8"))]
    assert timeouts, "found no UV_*_TIMEOUT_SECS constants in scripts/docker_start.sh"

    assert start_period_seconds() >= ATTEMPTS_PER_UV_STEP * sum(timeouts) + STARTUP_ALLOWANCE_SECS


def test_every_uv_step_takes_a_named_timeout() -> None:
    """The start-period test sums the UV_*_TIMEOUT_SECS constants, so a uv step timed any other way would
    escape it.
    """
    script = DOCKER_START_SH.read_text(encoding="utf-8")
    constants = {f'"${name}"' for name, _ in UV_TIMEOUT_CONSTANT.findall(script)}
    forwarded = '"${timeout_secs}"'  # a helper passing its caller's timeout through

    timeout_args = UV_STEP_CALL.findall(script)
    assert timeout_args, "found no uv step calls in scripts/docker_start.sh"

    assert set(timeout_args) <= constants | {forwarded}


def test_glue_banner_matches_docker_start_halt() -> None:
    """A start that fails in the glue reads like one that fails in docker_start.sh (D4)."""
    for script in (ADDON_RUN_SH, DOCKER_START_SH):
        text = script.read_text(encoding="utf-8")
        assert BANNER_RULE in text, script
        assert f'echo "  {BANNER_TITLE}' in text, script


def test_pinned_settings_outrank_hassette_toml(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """run.sh's exports are all real settings, and they win over a hassette.toml that sets each one differently
    (D6-D8, D10).
    """
    monkeypatch.setenv("SUPERVISOR_TOKEN", "supervisor-token")
    exports = HASSETTE_EXPORT.findall(ADDON_RUN_SH.read_text(encoding="utf-8"))
    assert exports, "found no HASSETTE__ exports in docker/addon/run.sh"
    for name, value in exports:
        monkeypatch.setenv(name, os.path.expandvars(shlex.split(value)[0]))
    monkeypatch.setenv("HASSETTE__CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("HASSETTE__DATA_DIR", str(tmp_path / "data"))

    toml = tmp_path / "hassette.toml"
    toml.write_text(
        "[hassette]\n"
        'base_url = "http://homeassistant.local:8123"\n'
        'token = "toml-token"\n'
        "[hassette.database]\n"
        'path = "/config/other.db"\n'
        "[hassette.logging]\n"
        'log_format = "json"\n'
        "[hassette.web_api]\n"
        'host = "127.0.0.1"\n'
        "port = 9999\n"
        "run = false\n"
        "run_ui = false\n"
        "auth_enabled = false\n"
        'trusted_proxies = ["10.0.0.1"]\n'
        'token_file = "/config/other_token"\n',
        encoding="utf-8",
    )

    class AddonConfig(HassetteConfig):
        model_config = HassetteConfig.model_config.copy() | {
            "cli_parse_args": False,
            "toml_file": str(toml),
            "env_file": None,
        }

    config = AddonConfig()
    web_api = config.web_api

    assert config.base_url == "http://supervisor/core"
    assert config.token is not None
    assert config.token.get_secret_value() == "supervisor-token"
    assert config.database.path == Path("/data/hassette.db")
    assert config.logging.log_format == "compact"
    assert (web_api.host, web_api.port) == ("0.0.0.0", 8126)
    assert web_api.run
    assert web_api.run_ui
    assert web_api.auth_enabled
    assert list(web_api.trusted_proxies) == ["172.30.32.2"]
    assert web_api.token_file == Path("/config/.web_api_token")


def image_data_dir(dockerfile: Path) -> PurePosixPath:
    # A one-line ENV, or one line of a multi-line ENV block (whose value is followed by " \").
    match = re.search(r"\bHASSETTE__DATA_DIR=([^\s\\]+)", dockerfile.read_text(encoding="utf-8"))
    assert match is not None, f"{dockerfile} no longer sets HASSETTE__DATA_DIR"
    return PurePosixPath(match[1])


def test_addon_data_dir_is_a_folder_in_the_config_folder() -> None:
    """data_dir is the config folder's `data` subfolder: users reach the config folder through Samba and the editor
    add-ons, so a refused owned file can be fixed by hand (/data is private to the add-on), and a subfolder keeps
    every store_key out of the user's own top-level folders (spec 167, D1).
    """
    assert image_data_dir(ADDON_DOCKERFILE) == PurePosixPath(CONFIG_FOLDER) / "data"
    assert f'CONFIG_ROOT="{CONFIG_FOLDER}"' in ADDON_RUN_SH.read_text(encoding="utf-8")


def test_plain_image_keeps_its_data_dir() -> None:
    """Plain Docker users mount /data themselves and can already reach it, so their files don't move (spec 167, D3)."""
    assert image_data_dir(DOCKERFILE) == PurePosixPath("/data")


def test_backup_hook_and_restore_read_the_images_data_dir() -> None:
    """backup_pre.sh runs with the image's environment, not run.sh's exports, so both scripts read the add-on
    image's HASSETTE__DATA_DIR rather than a literal path of their own (spec 165; spec 167, D3).
    """
    hook = ADDON_BACKUP_PRE_SH.read_text(encoding="utf-8")
    script = ADDON_RUN_SH.read_text(encoding="utf-8")

    assert 'DATA_DIR="${HASSETTE__DATA_DIR}"' in hook
    assert '-m hassette.core.owned_state_snapshot_cli snapshot "${DATA_DIR}"' in hook
    assert '-m hassette.core.owned_state_snapshot_cli restore "${HASSETTE__DATA_DIR}" ' in script
    assert "export HASSETTE__DATA_DIR" not in script, "the add-on image's ENV is the one owner of the path"
    assert os.access(ADDON_BACKUP_PRE_SH, os.X_OK), "Supervisor execs backup_pre.sh directly"


def test_snapshot_restore_runs_before_hassette_starts() -> None:
    """Restored snapshots have to be in place before hassette opens (or creates) the owned files (spec 165)."""
    script = ADDON_RUN_SH.read_text(encoding="utf-8")

    restore = script.index('"${VENV_PYTHON}" -m hassette.core.owned_state_snapshot_cli restore')

    assert restore < script.index("exec /app/scripts/docker_start.sh")


def test_seed_runs_before_anything_creates_the_data_dir() -> None:
    """The seed only fills an empty config folder, and data_dir is inside it, so seeding after the restore step (or
    anything else that creates data_dir) would leave fresh installs with no starter files (spec 167, Assumed).
    """
    script = ADDON_RUN_SH.read_text(encoding="utf-8")

    seed = script.index('cp -R "${SEED_DIR}/."')

    assert seed < script.index('"${VENV_PYTHON}" -m hassette.core.owned_state_snapshot_cli restore')


def test_start_removes_the_old_telemetry_snapshot() -> None:
    """Nothing writes or restores the pre-spec-165 telemetry snapshot, so start deletes it before backups carry it."""
    script = ADDON_RUN_SH.read_text(encoding="utf-8")

    assert "rm -f /data/backup/hassette-snapshot.db /data/backup/hassette-snapshot.db.*.tmp\n" in script
    assert "rmdir /data/backup 2>/dev/null || true\n" in script
