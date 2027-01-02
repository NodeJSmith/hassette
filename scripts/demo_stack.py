"""Shared demo stack lifecycle: fixture copy, compose up/down, signal handling.

``DemoStack`` is a context manager that starts the HA + hassette + Vite
compose stack and guarantees teardown on exit, signal, or interpreter
shutdown. Both ``hassette_demo.py`` and ``capture_screenshots.py`` import it
to avoid duplicating subprocess lifecycle management.

Example:
    with DemoStack() as demo:
        print(f"Frontend: http://localhost:{demo.vite_port}")
        signal.pause()
    # docker compose down runs automatically here
"""

import atexit
import contextlib
import ctypes
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from types import FrameType, TracebackType

from dotenv import dotenv_values

COMPOSE_PROJECT_NAME = "hassette-demo"
COMPOSE_UP_TIMEOUT_SECONDS = 120
COMPOSE_DOWN_TIMEOUT_SECONDS = 30

DEFAULT_HA_PORT = 18123
DEFAULT_HASSETTE_PORT = 18126
DEFAULT_VITE_PORT = 15173

# Names a local hass-hassette checkout whose integration the demo HA mounts instead of the pinned release.
HASS_HASSETTE_PATH_ENV = "HASS_HASSETTE_PATH"


class DemoStack:
    """Context manager for the compose-native demo stack.

    Copies the HA fixture config to a temp directory, runs
    ``docker compose up -d --wait``, and tears down (compose down +
    tmpdir cleanup) on ``__exit__``, SIGINT/SIGTERM, or atexit. With
    ``HASS_HASSETTE_PATH`` set, it layers in ``ha-demo.hass-hassette.yml`` so HA
    mounts that checkout's integration instead of the pinned release.
    """

    def __init__(self) -> None:
        self._repo_root = Path(__file__).resolve().parent.parent
        docker_dir = self._repo_root / "scripts" / "docker"
        self._compose_files = [docker_dir / "ha-demo.yml"]
        self._hass_hassette_path = resolve_hass_hassette_path(os.environ.get(HASS_HASSETTE_PATH_ENV))
        if self._hass_hassette_path is not None:
            self._compose_files.append(docker_dir / "ha-demo.hass-hassette.yml")
        self._ha_port = int(os.environ.get("DEMO_HA_PORT", DEFAULT_HA_PORT))
        self._hassette_port = int(os.environ.get("DEMO_HASSETTE_PORT", DEFAULT_HASSETTE_PORT))
        self._vite_port = int(os.environ.get("DEMO_VITE_PORT", DEFAULT_VITE_PORT))
        self._tmp_dir: str | None = None
        self._torn_down = False
        # Set once the pinned compose environment is built; teardown reuses it so `down` interpolates
        # the compose file the same way `up` did.
        self._compose_env: dict[str, str] | None = None

    @property
    def ha_port(self) -> int:
        return self._ha_port

    @property
    def hassette_port(self) -> int:
        return self._hassette_port

    @property
    def vite_port(self) -> int:
        return self._vite_port

    def compose_file_args(self) -> list[str]:
        """``-f <file>`` pairs for every compose file in the stack, in layering order."""
        return [arg for path in self._compose_files for arg in ("-f", str(path))]

    def __enter__(self) -> "DemoStack":
        docker_check = subprocess.run(
            ["docker", "compose", "version"],
            capture_output=True,
            cwd=str(self._repo_root),
            timeout=COMPOSE_DOWN_TIMEOUT_SECONDS,
        )
        if docker_check.returncode != 0:
            detail = docker_check.stderr.decode().strip() if docker_check.stderr else "unknown"
            raise RuntimeError(f"Docker is not running or not installed: {detail}")

        fixture_src = self._repo_root / "tests" / "fixtures" / "demo-ha-config"
        # Keep in sync with tests/system/conftest.py ha_container fixture (same ignore list)
        ignore = shutil.ignore_patterns(
            ".HA_VERSION",
            "home-assistant.log*",
            "known_devices.yaml",
            "blueprints",
            "core.area_registry",
            "core.device_registry",
            "core.entity_registry",
            "core.restore_state",
            "homeassistant.exposed_entities",
            "http",
            "http.auth",
            "person",
            "repairs.issue_registry",
            "trace.saved_traces",
        )
        self._tmp_dir = tempfile.mkdtemp(prefix="hassette-demo-")
        atexit.register(self._teardown)
        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)

        # uv run spawns Python as a child without forwarding signals.
        # If the parent (uv) is killed, this ensures the Python process
        # receives SIGTERM and runs teardown instead of orphaning.
        with contextlib.suppress(Exception):
            ctypes.CDLL("libc.so.6").prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG

        try:
            shutil.copytree(str(fixture_src), self._tmp_dir, dirs_exist_ok=True, ignore=ignore)
        except Exception:
            shutil.rmtree(self._tmp_dir, ignore_errors=True)
            self._tmp_dir = None
            raise

        # Pre-create so Docker doesn't auto-create these as root on first mount
        (self._repo_root / ".demo-data").mkdir(exist_ok=True)
        (Path(self._tmp_dir) / "custom_components" / "hassette").mkdir(parents=True, exist_ok=True)

        env = {
            **os.environ,
            "HA_CONFIG_PATH": self._tmp_dir,
            "DEMO_HA_PORT": str(self._ha_port),
            "DEMO_HASSETTE_PORT": str(self._hassette_port),
            "DEMO_VITE_PORT": str(self._vite_port),
            "HOST_UID": str(os.getuid()),
            "HOST_GID": str(os.getgid()),
        }
        # Pin the fixture credentials even if the invoking shell exports its own
        # HA_ACCESS_TOKEN/DEMO_USERNAME/DEMO_PASSWORD -- Docker Compose's interpolation precedence favors
        # the process env over the .env file (docs.docker.com/compose/how-tos/environment-
        # variables/variable-interpolation), so an inherited value would otherwise silently
        # override the token baked into tests/fixtures/demo-ha-config/.storage/auth, while
        # capture_screenshots.py and demo-verify (which read scripts/docker/.env directly)
        # would keep using the fixture value -- a mismatch between what the containers
        # authenticate with and what the scripts send. Fails loudly (like conftest.py's
        # HA_TOKEN) rather than silently falling back to an inherited/absent value, which
        # would just be a quieter instance of the same bug this pinning fixes. HASS_HASSETTE_VERSION
        # is pinned for the same reason: an inherited value would install a different release.
        # Keep in sync with tests/system/conftest.py's ha_container fixture (same pinning,
        # scoped to HA_ACCESS_TOKEN only since that compose stack has no hassette service).
        # Parsed fresh per DemoStack() instantiation rather than cached at module level like
        # conftest.py's HA_TOKEN -- this class has no import-time hook to do that caching in.
        fixture_env_path = self._repo_root / "scripts" / "docker" / ".env"
        fixture_env = dotenv_values(fixture_env_path)
        for key in ("HA_ACCESS_TOKEN", "DEMO_USERNAME", "DEMO_PASSWORD", "HASS_HASSETTE_VERSION"):
            value = fixture_env.get(key)
            if not value:
                self._teardown()
                raise RuntimeError(f"{key} not found in {fixture_env_path}")
            env[key] = value
        if self._hass_hassette_path is None:
            env.pop(HASS_HASSETTE_PATH_ENV, None)
        else:
            env[HASS_HASSETTE_PATH_ENV] = str(self._hass_hassette_path)
        self._compose_env = env

        try:
            result = subprocess.run(
                [
                    "docker",
                    "compose",
                    *self.compose_file_args(),
                    "-p",
                    COMPOSE_PROJECT_NAME,
                    "up",
                    "-d",
                    "--wait",
                ],
                check=False,
                env=env,
                cwd=str(self._repo_root),
                timeout=COMPOSE_UP_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            self._teardown()
            raise RuntimeError(
                f"docker compose up did not become healthy within {COMPOSE_UP_TIMEOUT_SECONDS}s"
            ) from None
        if result.returncode != 0:
            self._teardown()
            raise RuntimeError(f"docker compose up failed (exit code {result.returncode})")

        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self._teardown()

    def _teardown(self) -> None:
        """Tear down compose services and the fixture tmpdir. Idempotent."""
        if self._torn_down:
            return
        self._torn_down = True

        # Block signals during cleanup so a second Ctrl-C can't interrupt
        # compose down. No restore needed — every caller exits the process
        # immediately after teardown returns (_signal_handler, __exit__, atexit).
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)

        with contextlib.suppress(Exception):
            subprocess.run(
                [
                    "docker",
                    "compose",
                    *self.compose_file_args(),
                    "-p",
                    COMPOSE_PROJECT_NAME,
                    "down",
                    "--remove-orphans",
                    "--volumes",
                ],
                check=False,
                env=self._compose_env,
                cwd=str(self._repo_root),
                timeout=COMPOSE_DOWN_TIMEOUT_SECONDS,
            )

        if self._tmp_dir is not None:
            # HA creates root-owned dirs (e.g. blueprints/) inside the bind-mounted
            # config path. shutil.rmtree can't delete those as a non-root user.
            # Clear root-owned contents via a throwaway container first.
            with contextlib.suppress(Exception):
                subprocess.run(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "-v",
                        f"{self._tmp_dir}:/d",
                        "python:3.14-slim",
                        "sh",
                        "-c",
                        # Three globs to cover all entries: * (visible), .[!.]* (dotfiles),
                        # ..?* (entries starting with ..). || true avoids failure if a
                        # glob expands to nothing.
                        "rm -rf /d/* /d/.[!.]* /d/..?* || true",
                    ],
                    check=False,
                    capture_output=True,
                    timeout=10,
                )
            shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def _signal_handler(self, _signum: int, _frame: FrameType | None) -> None:
        self._teardown()
        sys.exit(0)


def resolve_hass_hassette_path(raw: str | None) -> Path | None:
    """Resolve ``HASS_HASSETTE_PATH`` to an absolute hass-hassette checkout, or None when unset.

    Compose resolves a relative bind source from the compose file's directory and never expands
    ``~``, so the path is made absolute here before compose sees it.

    Raises:
        RuntimeError: The path has no ``custom_components/hassette`` directory.
    """
    if not raw:
        return None
    checkout = Path(raw).expanduser().resolve()
    if not (checkout / "custom_components" / "hassette").is_dir():
        raise RuntimeError(
            f"{HASS_HASSETTE_PATH_ENV}={raw!r} resolves to {checkout}, which has no custom_components/hassette;"
            " point it at a hass-hassette checkout"
        )
    return checkout
