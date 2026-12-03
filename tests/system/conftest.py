"""System test fixtures."""

import asyncio
import contextlib
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import IO, Any, NoReturn, TypeVar

import httpx2 as httpx
import pytest
from dotenv import dotenv_values
from pydantic import SecretStr
from pydantic_settings import SettingsConfigDict
from websockets.sync.client import connect

from hassette import Hassette
from hassette.api import Api
from hassette.bus import Bus
from hassette.config.config import HassetteConfig
from hassette.config.models import AppsConfig, LifecycleConfig, WebApiConfig
from hassette.events import Event, RawStateChangeEvent
from hassette.scheduler import Scheduler
from hassette.testing import wait_for
from hassette.types.types import RawAppDict
from hassette.utils.app_utils import find_unconfigured_app_classes, suggested_app_key

logger = logging.getLogger(__name__)

COMPOSE_FILE = Path(__file__).parent / "docker-compose.yml"
FIXTURE_DIR = Path(__file__).parent.parent / "fixtures" / "ha-config"

# Single source of truth: scripts/docker/.env (tests/system/.env symlinks to it).
_DEMO_ENV_PATH = Path(__file__).parent / ".env"
_DEMO_ENV = dotenv_values(_DEMO_ENV_PATH)
_HA_TOKEN = _DEMO_ENV.get("HA_ACCESS_TOKEN")
if not _HA_TOKEN:
    raise RuntimeError(f"HA_ACCESS_TOKEN not found in {_DEMO_ENV_PATH}")
HA_TOKEN: str = _HA_TOKEN

# docker-compose.yml publishes the container's 8123 on this same host port, interpolating
# it from the same .env file — so the URL the tests poll cannot drift from the mapping.
_HA_PORT = _DEMO_ENV.get("SYSTEM_HA_PORT")
if not _HA_PORT:
    raise RuntimeError(f"SYSTEM_HA_PORT not found in {_DEMO_ENV_PATH}")
HA_URL = f"http://localhost:{_HA_PORT}"
# The hass-hassette release docker-compose.yml's init service installs into HA (see test_hass_hassette.py).
_HASS_HASSETTE_VERSION = _DEMO_ENV.get("HASS_HASSETTE_VERSION")
if not _HASS_HASSETTE_VERSION:
    raise RuntimeError(f"HASS_HASSETTE_VERSION not found in {_DEMO_ENV_PATH}")
# False when HA_VERSION in the environment picks an image other than the .env pin (the HA dev canary
# runs against `dev`). Checks that only make sense for the pinned release (stale allowlists) skip then.
HA_IMAGE_IS_PIN = os.environ.get("HA_VERSION", _DEMO_ENV.get("HA_VERSION")) == _DEMO_ENV.get("HA_VERSION")
HA_CONTAINER_NAME = "hassette-system-ha"
STARTUP_TIMEOUT = 60  # seconds
# Prefix of the ha_container fixture's startup failures. tools/release/ha_dev_canary.py matches it to
# report a container that never started as one <startup> failure instead of every test that needed HA.
HA_STARTUP_FAILURE = "HA container failed to start"
# Real startup attempts before ha_container re-raises its last failure without touching Docker. pytest-rerunfailures
# re-runs a failed session fixture for every dependent test, so without a cap a container that never starts costs
# a full compose up + readiness wait per test attempt. 3 = the first run plus `--reruns 2` in noxfile.py's
# _run_system_tests, so the first test still gets its usual retries.
STARTUP_ATTEMPTS = 3
_STARTUP_ATTEMPTS_KEY = pytest.StashKey[int]()
_STARTUP_ERROR_KEY = pytest.StashKey[str]()
SHUTDOWN_TIMEOUT = LifecycleConfig.model_fields["total_shutdown_timeout_seconds"].default

EventT = TypeVar("EventT", bound=Event[Any])
T = TypeVar("T")


class SystemTestConfig(HassetteConfig):
    """HassetteConfig subclass that disables CLI arg parsing for system tests."""

    model_config = HassetteConfig.model_config.copy() | SettingsConfigDict(
        cli_parse_args=False,
        env_file=[],
        toml_file=[],
    )

    def model_post_init(self, *args):
        # Skip default overrides applied in production config.
        pass


@pytest.fixture(autouse=True)
def scrub_inherited_hassette_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove the invoking shell's ``HASSETTE_*``/``HASSETTE__*`` vars for each system test.

    ``SystemTestConfig`` still reads the env settings source, and default factories
    (``resolve_locations``, ``get_log_level``) read these vars directly, so a developer's
    exported values (e.g. ``HASSETTE__CLI__AUTH_TOKEN`` for a real server) would otherwise leak
    into the test server, the CLI client, and spawned ``hassette run`` subprocesses. Matching is
    case-insensitive because pydantic-settings env lookup is. Session-scoped fixtures such as
    ``ha_container`` are set up before this runs, so the docker compose environment is untouched.
    """
    for name in list(os.environ):
        if name.upper().startswith("HASSETTE_"):
            monkeypatch.delenv(name)


@pytest.fixture(scope="session")
def ha_container(tmp_path_factory: pytest.TempPathFactory, request: pytest.FixtureRequest) -> Iterator[str]:
    """Start the HA Docker container for the test session and tear it down after.

    Copies the committed fixture files to a temporary directory before starting
    the container, so HA's writes (log files, updated .storage/ entries) never
    pollute the repository working tree.

    Yields the base URL for the running Home Assistant instance. After ``STARTUP_ATTEMPTS`` failed
    starts it fails straight away with the last startup error.
    """
    stash = request.config.stash
    if stash.get(_STARTUP_ATTEMPTS_KEY, 0) >= STARTUP_ATTEMPTS:
        pytest.fail(stash[_STARTUP_ERROR_KEY])
    stash[_STARTUP_ATTEMPTS_KEY] = stash.get(_STARTUP_ATTEMPTS_KEY, 0) + 1

    def fail_startup(detail: str) -> NoReturn:
        stash[_STARTUP_ERROR_KEY] = f"{HA_STARTUP_FAILURE}: {detail}"
        pytest.fail(stash[_STARTUP_ERROR_KEY])

    # Copy only the committed fixture files — skip HA runtime artifacts.
    # This prevents root-owned files from previous container runs from
    # polluting the copy and causing PermissionError.
    _ignore = shutil.ignore_patterns(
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
    config_tmp = tmp_path_factory.mktemp("ha-config")
    shutil.copytree(FIXTURE_DIR, config_tmp, dirs_exist_ok=True, ignore=_ignore)
    # The hass-hassette volume mounts here; pre-creating it keeps Docker from making it root-owned,
    # which pytest could not clean up.
    (config_tmp / "custom_components" / "hassette").mkdir(parents=True)
    # Loading automation: and script: makes HA copy its default blueprints into these folders unless
    # they already exist; pre-creating them empty keeps HA from leaving root-owned files there too.
    for domain in ("automation", "script"):
        (config_tmp / "blueprints" / domain / "homeassistant").mkdir(parents=True)

    # Pin HA_ACCESS_TOKEN, SYSTEM_HA_PORT and HASS_HASSETTE_VERSION to the fixture values even if
    # the invoking shell exports its own — Docker Compose's interpolation precedence favors the
    # process env over the .env file (docs.docker.com/compose/how-tos/environment-variables/variable-interpolation).
    # An inherited HA_ACCESS_TOKEN would silently override the token baked into
    # tests/fixtures/ha-config/.storage/auth and break the HA container's healthcheck; an
    # inherited SYSTEM_HA_PORT would publish the container on a port that HA_URL — resolved from
    # the .env file alone — does not poll, so readiness would time out after STARTUP_TIMEOUT; an
    # inherited HASS_HASSETTE_VERSION would test a different release than the one Renovate tracks.
    # Keep in sync with scripts/demo_stack.py's DemoStack.__enter__ (same pinning, plus
    # DEMO_AUTH_TOKEN there since that compose stack also runs a hassette service).
    env = {
        **os.environ,
        "HA_CONFIG_PATH": str(config_tmp),
        "HA_ACCESS_TOKEN": HA_TOKEN,
        "SYSTEM_HA_PORT": _HA_PORT,
        "HASS_HASSETTE_VERSION": _HASS_HASSETTE_VERSION,
    }
    compose = ["docker", "compose", "-f", str(COMPOSE_FILE)]
    up = subprocess.run([*compose, "up", "-d", "homeassistant"], check=False, env=env)
    if up.returncode != 0:
        # HA waits on the hass-hassette download, so its log is the likeliest explanation.
        logs = subprocess.run([*compose, "logs", "hass-hassette"], capture_output=True, text=True, env=env)
        subprocess.run([*compose, "down", "-v"], check=False, env=env)
        fail_startup(f"docker compose up failed (exit {up.returncode}); hass-hassette log:\n{logs.stdout}{logs.stderr}")
    try:
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            try:
                r = httpx.get(
                    f"{HA_URL}/api/",
                    headers={"Authorization": f"Bearer {HA_TOKEN}"},
                    timeout=3,
                )
                if r.status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(2)
        else:
            fail_startup(f"HA did not become ready within {STARTUP_TIMEOUT}s")

        yield HA_URL
    finally:
        subprocess.run([*compose, "down", "-v"], check=False, env=env)


def session_ready(hassette: Hassette) -> bool:
    """Check if Hassette is fully ready: session, WebSocket, and app bootstrap complete.

    session_id > 0 becomes true after Phase 1 (database + session creation).
    websocket_service.is_ready() fires after the service lifecycle is wired (independent of HA
    connectivity — see ``WebsocketService.on_initialize()``). app_handler.is_ready() fires once
    the handler is wired; has_bootstrapped() marks completed app bootstrap, which under
    ``AppBootstrapCoordinator`` only resolves once Home Assistant reaches external readiness and
    an initial state snapshot commits. This predicate is therefore only reachable when HA is
    available — no-HA scenarios must use ``dashboard_ready_without_apps`` instead, or bootstrap
    never completes and this loops until the caller's timeout, since the WebSocket retries
    without end.
    """
    try:
        return (
            hassette.session_id > 0
            and hassette.websocket_service.is_ready()
            and hassette.app_handler.is_ready()
            and hassette.app_handler.has_bootstrapped()
        )
    except RuntimeError:
        return False


def dashboard_ready_without_apps(hassette: Hassette) -> bool:
    """Check if the web API is serving while Home Assistant remains unreachable and apps wait.

    Deliberately omits ``app_handler.has_bootstrapped()``: under ``AppBootstrapCoordinator``,
    app bootstrap intentionally stays blocked until Home Assistant reaches external WebSocket
    readiness and an initial state snapshot commits (see design/specs/089-issue-1484-lifecycle),
    so a no-HA startup test must not wait on it. Used by no-HA system tests as the
    ``ready_check`` for ``startup_context`` in place of ``session_ready``.
    """
    try:
        return (
            hassette.session_id > 0
            and hassette.websocket_service.is_ready()
            and hassette._web_api_service is not None  # pyright: ignore[reportPrivateUsage]
            and hassette._web_api_service.is_ready()  # pyright: ignore[reportPrivateUsage]
        )
    except RuntimeError:
        return False


@asynccontextmanager
async def startup_context(
    config: HassetteConfig,
    timeout: int = 30,
    *,
    ready_check: Callable[[Hassette], bool] = session_ready,
) -> AsyncIterator[Hassette]:
    """Run Hassette.run_forever() in a background task until ready, then yield for assertions.

    Args:
        config: The HassetteConfig to use when constructing the Hassette instance.
        timeout: Maximum seconds to wait for Hassette to reach a running state.
        ready_check: Predicate deciding when Hassette has reached the state under test. Defaults
            to ``session_ready`` (full readiness, including app bootstrap). No-HA scenarios must
            pass ``dashboard_ready_without_apps`` — waiting on ``session_ready`` would loop until
            ``timeout``, since the WebSocket retries without end.

    Yields:
        The running Hassette instance.

    Raises:
        TimeoutError: If Hassette does not reach the ready state within ``timeout`` seconds.
    """
    hassette = Hassette(config)
    hassette.wire_services()
    loop = asyncio.get_running_loop()
    # Capture the factory before run_forever() installs its own (Hassette.run_forever() routes
    # every new task through this instance's TaskBucket via loop.set_task_factory()). Restored
    # unconditionally below — mirrors HassetteHarness._restore_context_and_loop() and
    # tests/integration/conftest.py::hassette_instance, which close the same gap for the same
    # reason: a shutdown that times out or gets force-cancelled can leave the loop routing
    # create_task() through this instance's now-sealed TaskBucket, which crashes any later task
    # creation on the shared session loop (e.g. pytest-asyncio's own async-generator teardown
    # machinery) with "sealed and rejected new work".
    previous_task_factory = loop.get_task_factory()
    task = asyncio.create_task(hassette.run_forever())
    try:
        deadline = loop.time() + timeout
        while not ready_check(hassette):
            if task.done():
                await task  # re-raises any startup exception immediately
                raise RuntimeError("Hassette exited during startup without reaching running state")
            if loop.time() > deadline:
                task.cancel()
                raise TimeoutError(f"Hassette did not reach running state within {timeout}s")
            await asyncio.sleep(0.1)
        yield hassette
    finally:
        try:
            hassette.shutdown_event.set()
            try:
                await asyncio.wait_for(task, timeout=SHUTDOWN_TIMEOUT)
            except asyncio.CancelledError:  # noqa: ASYNC103 — shutdown already triggered; cancellation is the expected path
                pass  # noqa: ASYNC104
            except TimeoutError:
                logger.warning("Hassette shutdown timed out after 15s — forcing fallback")
            if not hassette.shutdown_completed:
                with contextlib.suppress(Exception):
                    await hassette.shutdown()
            await asyncio.sleep(0)
        finally:
            loop.set_task_factory(previous_task_factory)


async def in_own_context(phase: Callable[[], Coroutine[Any, Any, T]]) -> T:
    """Run ``phase`` in its own task and return its result, for a test that starts hassette more than once.

    ``wire_services`` sets the ``HASSETTE_INSTANCE`` and ``HASSETTE_CONFIG`` context vars, which refuse a second
    instance in the same context. A task runs in a copy of its creator's context, so each startup's vars stay in
    that copy.
    """
    return await asyncio.create_task(phase())


@asynccontextmanager
async def live_web_server(config: HassetteConfig, base_url: str) -> AsyncIterator[Hassette]:
    """Boot Hassette with the web API enabled and wait until it accepts connections."""
    async with startup_context(config) as hassette:
        await wait_for_web_server(base_url)
        yield hassette


@asynccontextmanager
async def live_web_client(
    config: HassetteConfig, base_url: str, *, headers: dict[str, str] | None = None
) -> AsyncIterator[httpx.AsyncClient]:
    """``live_web_server`` plus an httpx client bound to ``base_url`` (10s default timeout)."""
    async with (
        live_web_server(config, base_url),
        httpx.AsyncClient(base_url=base_url, headers=headers, timeout=10.0) as client,
    ):
        yield client


def make_system_config(ha_url: str, tmp_path: Path) -> HassetteConfig:
    """Build a minimal HassetteConfig pointing at the system test HA container.

    Args:
        ha_url: Base URL of the running Home Assistant instance.
        tmp_path: Per-test temporary directory used for ``data_dir`` and ``app_dir``.

    Returns:
        A configured HassetteConfig instance.
    """
    app_dir = tmp_path / "apps"
    app_dir.mkdir(exist_ok=True)

    return SystemTestConfig(
        base_url=ha_url,
        token=SecretStr(HA_TOKEN),
        data_dir=tmp_path / "data",
        apps=AppsConfig(directory=app_dir),
        web_api=WebApiConfig(run=False),
        lifecycle=LifecycleConfig(startup_timeout_seconds=30),
    )


def app_entries(app_dir: Path) -> dict[str, RawAppDict]:
    """An app entry for every app class in `app_dir`, keyed by class name so a class-name lookup finds its key.

    Reuses the unconfigured-app scan with nothing configured, so every class it finds gets an entry, named the
    way the scan's warning would suggest; the scan's own behavior is pinned in
    ``tests/unit/utils/test_unconfigured_apps.py``.
    """
    entries: dict[str, RawAppDict] = {}
    names: set[str] = set()
    for path, class_name in find_unconfigured_app_classes(app_dir, set()).unconfigured:
        name = suggested_app_key(class_name, names)
        names.add(name)
        entries[class_name] = RawAppDict(
            filename=path.relative_to(app_dir.resolve()).as_posix(),
            class_name=class_name,
            config={"instance_name": name},
        )
    return entries


def with_app_entries(config: HassetteConfig, app_dir: Path) -> HassetteConfig:
    """Return a deep copy of `config` reading `app_dir`, with an entry for every app class in it."""
    config = config.model_copy(deep=True)
    config.apps = AppsConfig.model_validate(
        {"directory": app_dir, "warn_unconfigured": config.apps.warn_unconfigured, **app_entries(app_dir)}
    )
    return config


def get_scheduler(hassette: Hassette) -> Scheduler:
    """Return the running Hassette instance's framework-level Scheduler.

    Shared by scheduler system tests so the private ``_scheduler`` access lives in one place;
    pair it with ``make_fired_recorder()`` when the test only needs to observe "did this job fire."

    Args:
        hassette: A running Hassette instance, e.g. the one yielded by ``startup_context()``.

    Returns:
        The Scheduler the instance wired up during ``wire_services()``.
    """
    scheduler = hassette._scheduler  # pyright: ignore[reportPrivateUsage]
    assert scheduler is not None, "Hassette.wire_services() has not created the scheduler"
    return scheduler


def make_fired_recorder() -> tuple[list[int], Callable[[], Awaitable[None]]]:
    """Return a list and an async callback that appends ``1`` to it each time it runs.

    Shared by scheduler system tests that only need to observe "did this job fire."
    """
    fired: list[int] = []

    async def _callback() -> None:
        fired.append(1)

    return fired, _callback


def make_event_collector(event_type: type[EventT]) -> tuple[list[EventT], Callable[[EventT], Awaitable[None]]]:
    """Return a list and an async bus handler that appends every event it receives to that list.

    Register the handler with any ``bus.on_*`` call; the registration kwargs stay with the caller.

    Args:
        event_type: The event type the handler is annotated with (e.g. ``RawStateChangeEvent``).
            The bus injects the event by the handler's parameter annotation, and a TypeVar
            annotation matches nothing, so the concrete type is set on the handler at runtime.
    """
    received: list[EventT] = []

    async def _capture(event: EventT) -> None:
        received.append(event)

    _capture.__annotations__["event"] = event_type
    return received, _capture


def free_port() -> int:
    """Find a free TCP port by binding a socket and releasing it.

    Avoids port conflicts between parallel test runs. Shared by every system test that needs
    a dynamically assigned port (the web API here, or a whole subprocess's web API in
    test_sigint_shutdown.py).
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", 0))
        return sock.getsockname()[1]


def hassette_run_env(data_dir: Path, port: int, **settings: str) -> dict[str, str]:
    """Environment for a ``hassette run`` subprocess: the test's own, plus a data dir, a local web API with
    auth off on `port`, and any extra `settings` (``HASSETTE__...`` names to values).
    """
    return {
        **os.environ,
        "HASSETTE__DATA_DIR": str(data_dir),
        "HASSETTE__WEB_API__RUN": "true",
        "HASSETTE__WEB_API__PORT": str(port),
        "HASSETTE__WEB_API__HOST": "127.0.0.1",
        "HASSETTE__WEB_API__AUTH_ENABLED": "false",
        **settings,
    }


def spawn_hassette_run(cwd: Path, env: dict[str, str], ha_url: str, stdout: int | IO[str]) -> subprocess.Popen[str]:
    """Start ``python -m hassette run`` against `ha_url` from `cwd`, with stderr merged into `stdout`."""
    return subprocess.Popen(
        [sys.executable, "-m", "hassette", "run", "--token", HA_TOKEN, "--ha-url", ha_url],
        cwd=cwd,
        env=env,
        stdout=stdout,
        stderr=subprocess.STDOUT,
        text=True,
    )


def make_web_system_config(
    ha_url: str, tmp_path: Path, *, host: str = "127.0.0.1", auth_token: str | None = None
) -> tuple[HassetteConfig, str]:
    """Build a HassetteConfig with the web API enabled, using a dynamically assigned port.

    Args:
        ha_url: Base URL of the running Home Assistant instance.
        tmp_path: Per-test temporary directory used for ``data_dir`` and ``app_dir``.
        host: Address the web API binds. A non-loopback host requires ``auth_token``.
        auth_token: Bearer token the web API requires; ``None`` disables auth.

    Returns:
        A tuple of ``(config, base_url)``. ``base_url`` is always the loopback address
        (``http://127.0.0.1:PORT``) the test process reaches the web API on, whatever ``host`` is.
    """
    port = free_port()

    app_dir = tmp_path / "apps"
    app_dir.mkdir(exist_ok=True)

    config = SystemTestConfig(
        base_url=ha_url,
        token=SecretStr(HA_TOKEN),
        data_dir=tmp_path / "data",
        apps=AppsConfig(directory=app_dir),
        web_api=WebApiConfig(
            run=True,
            port=port,
            host=host,
            auth_enabled=auth_token is not None,
            auth_token=SecretStr(auth_token) if auth_token is not None else None,
        ),
        lifecycle=LifecycleConfig(startup_timeout_seconds=30),
    )
    return config, f"http://127.0.0.1:{port}"


async def toggle_and_capture(
    bus: Bus,
    api: Api,
    entity_id: str,
    *,
    service_domain: str = "light",
    service_action: str = "toggle",
    timeout: float = 10.0,
) -> list[RawStateChangeEvent]:
    """Register a state-change handler, toggle an entity, and wait for at least one event.

    Registers a ``bus.on_state_change`` handler for ``entity_id``, calls
    ``api.call_service`` to trigger the given service, then waits (via
    ``wait_for``) until at least one event is captured.

    Args:
        bus: The Bus instance to subscribe on.
        api: The Api instance to call the service through.
        entity_id: The entity ID to watch and toggle (e.g. ``"light.kitchen_lights"``).
        service_domain: The HA service domain (default ``"light"``).
        service_action: The HA service action (default ``"toggle"``).
        timeout: Maximum seconds to wait for an event to arrive (default 10.0).

    Returns:
        The list of captured ``RawStateChangeEvent`` objects (at least one).
    """
    captured, capture = make_event_collector(RawStateChangeEvent)

    sub = await bus.on_state_change(entity_id, handler=capture, name="toggle_and_capture")
    assert sub.listener.db_id is not None
    await api.call_service(service_domain, service_action, {"entity_id": entity_id})
    await wait_for(lambda: len(captured) >= 1, timeout=timeout, desc=f"state_changed event for {entity_id}")
    return captured


async def wait_for_web_server(base_url: str, *, timeout: float = 30.0) -> None:
    """Poll the liveness endpoint until the web server responds.

    The uvicorn server starts asynchronously alongside Hassette's other services;
    it may take a second or two before it accepts connections. Uses ``/api/health/live``
    rather than the aggregate ``/api/health`` because it is one of the default-deny
    middleware's auth exemptions — it works regardless of ``auth_enabled``, unlike
    ``/api/health``, which requires a credential like any other ``/api/*`` route.
    """
    deadline = asyncio.get_running_loop().time() + timeout
    last_exc: Exception | None = None
    async with httpx.AsyncClient() as client:
        while asyncio.get_running_loop().time() < deadline:
            try:
                r = await client.get(f"{base_url}/api/health/live", timeout=2.0)
                if r.status_code in (200, 503):
                    return
            except Exception as exc:
                last_exc = exc
            await asyncio.sleep(0.2)
    raise TimeoutError(f"Web server at {base_url} did not start within {timeout}s: {last_exc}")


def wait_for_ha_ready(base_url: str = HA_URL, *, timeout: float = 60.0, stable_checks: int = 3) -> None:
    """Block until HA's REST API responds 200 consistently and a WebSocket handshake succeeds.

    A single REST 200 is not sufficient — after a docker restart, HA may
    accept REST requests while its WebSocket handler is still initializing,
    causing connections to drop ~10s later. This function requires consecutive
    REST successes, then verifies a WebSocket can connect and authenticate.
    """
    deadline = time.monotonic() + timeout

    # Phase 1: consecutive REST checks
    consecutive = 0
    while time.monotonic() < deadline:
        try:
            r = httpx.get(
                f"{base_url}/api/",
                headers={"Authorization": f"Bearer {HA_TOKEN}"},
                timeout=3,
            )
            if r.status_code == 200:
                consecutive += 1
                if consecutive >= stable_checks:
                    break
            else:
                consecutive = 0
        except Exception:
            consecutive = 0
        time.sleep(1)
    else:
        raise TimeoutError(f"HA REST API did not stabilize within {timeout}s")

    # Phase 2: verify WebSocket connects, authenticates, and stays open briefly.
    # HA may accept the WS handshake but drop it seconds later while still
    # initializing — holding the connection for a few seconds catches this.
    ws_url = base_url.replace("http", "ws") + "/api/websocket"
    while time.monotonic() < deadline:
        try:
            ws_probe(ws_url, hold_seconds=3)
            return
        except Exception:
            time.sleep(1)
    raise TimeoutError(f"HA WebSocket did not stabilize within {timeout}s")


def ws_probe(ws_url: str, hold_seconds: float = 3) -> None:
    """Open a WebSocket, authenticate, hold for ``hold_seconds``, then close.

    Raises on any failure — connection refused, auth rejected, or HA dropping
    the connection during the hold window. Uses the synchronous websockets
    client to avoid conflicts with the test's running event loop.

    Defense-in-depth: production code (WebsocketService.serve()'s reconnect loop)
    handles post-authentication drops automatically, so system tests don't rely
    on this probe as their primary stability guard. However, the probe is retained
    here because it catches the same HA startup-window flakiness at the fixture
    level — before any test starts — which reduces test noise and avoids waiting
    for Hassette's backoff timers during normal CI runs.
    """
    with connect(ws_url) as ws:
        msg = json.loads(ws.recv(timeout=5))
        assert msg["type"] == "auth_required"
        ws.send(json.dumps({"type": "auth", "access_token": HA_TOKEN}))
        msg = json.loads(ws.recv(timeout=5))
        if msg["type"] != "auth_ok":
            raise RuntimeError(f"WS auth failed: {msg}")
        time.sleep(hold_seconds)


@pytest.fixture(scope="session")
def system_app_dir() -> Path:
    """Return the directory containing system test app fixtures.

    Returns:
        Path to ``tests/system/apps/``.
    """
    return Path(__file__).parent / "apps"
