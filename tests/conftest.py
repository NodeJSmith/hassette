import asyncio
import atexit
import faulthandler
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import AsyncIterator, MutableMapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import tomli_w
from pydantic import Field, SecretStr

import hassette.core.block_io_guard as block_io_guard
from hassette import HassetteConfig
from hassette import context as hassette_context
from hassette.config.models import (
    AppsConfig,
    LifecycleConfig,
    LoggingConfig,
    WebSocketConfig,
)
from hassette.config.web_models import WebApiConfig
from hassette.const import HASSETTE_LOGGER_NAME
from hassette.core.database.migration_runner import run_migrations
from hassette.models.states.catalog import restore_catalog, snapshot_catalog
from hassette.task_bucket import TaskBucket
from tests.support.app_manifests import TEST_APPS_PATH

if TYPE_CHECKING:
    from hassette.testing import HassetteHarness

# Seconds to wait after the session reports its result before declaring the interpreter
# wedged at shutdown. Normal teardown finishes well within this even under load; a leaked
# non-daemon thread hangs it for minutes. Set above worst-case healthy teardown, well below
# CI's job timeout.
EXIT_WATCHDOG_TIMEOUT = 60  # seconds

TEST_DATA_PATH = Path.cwd().joinpath("tests", "data")
TEST_CONFIG_PATH = TEST_DATA_PATH / "config"
TEST_EVENTS_PATH = TEST_DATA_PATH / "events"
TEST_API_RESPONSES_PATH = TEST_DATA_PATH / "api_responses"

ENV_FILE = TEST_CONFIG_PATH / ".env"
TEST_TOML_FILE = TEST_CONFIG_PATH / "hassette.toml"
APPS_TOML_TEMPLATE = TEST_CONFIG_PATH / "hassette_apps.toml"

# Env var name (lowercased) that sets data_dir. pydantic-settings matches env names
# case-insensitively, so every case variant must be dropped, not just the uppercase spelling.
DATA_DIR_ENV_VAR = "hassette__data_dir"

# Per-process scratch data dir shared by every TestConfig instance. Created lazily (one per xdist
# worker) so the suite never touches the platform user data dir a local `hassette run` uses.
_scratch_data_dir: Path | None = None


def drop_data_dir_env_vars(environ: MutableMapping[str, str]) -> None:
    """Remove every case variant of the data-dir env var from ``environ``.

    An exported data-dir env var outranks TestConfig's scratch default in pydantic-settings source
    precedence, and is also read by `default_data_dir()`, so no test config may see one.
    """
    for key in [k for k in environ if k.lower() == DATA_DIR_ENV_VAR]:
        del environ[key]


drop_data_dir_env_vars(os.environ)

assert ENV_FILE.exists(), f"Environment file {ENV_FILE} does not exist"
assert TEST_TOML_FILE.exists(), f"Test TOML file {TEST_TOML_FILE} does not exist"
assert APPS_TOML_TEMPLATE.exists(), f"Apps TOML template {APPS_TOML_TEMPLATE} does not exist"

# this wants package.nested_directories.final_file_name
# do not include the name of the fixture
pytest_plugins: list[str] = [
    "hassette.testing.fixtures",
    "tests.support.fixtures",
    "tests.support.resource_tracker",
    # docker_project_dir, for the Docker entrypoint tests (tests/test_docker_*.py)
    "tests.support.docker",
    # Saves each process's coverage during the run instead of leaving it to atexit, which xdist
    # may kill a worker before it reaches. Registered here rather than passed as `-p` from the
    # noxfile because pytest resolves `-p` before the repo root is on sys.path. No-ops unless
    # coverage was started by the nox sessions' .pth file. See tests/coverage_integrity.py.
    "tests.coverage_integrity",
    # Shows the hung test's stacks in the CI log when a worker is killed by --timeout.
    "tests.worker_timeout_report",
]


def pytest_sessionfinish(exitstatus: int) -> None:
    """Diagnostic watchdog: dump thread state and force-exit if the interpreter hangs.

    aiosqlite worker threads are set to daemon in DatabaseService.on_initialize(), so they
    no longer block interpreter exit. This watchdog is retained as a diagnostic safety net
    — if something else introduces a non-daemon thread leak, the watchdog catches it
    instead of letting CI hang to the job timeout. Registered at the root conftest so it
    protects every suite (unit, integration, e2e, system), not just tests/system/.
    """

    def force_exit_if_stalled() -> None:
        time.sleep(EXIT_WATCHDOG_TIMEOUT)
        non_daemon = [
            t for t in threading.enumerate() if t.is_alive() and not t.daemon and t is not threading.main_thread()
        ]
        if not non_daemon:
            return
        sys.stderr.write(
            f"\n[conftest] interpreter still alive {EXIT_WATCHDOG_TIMEOUT}s after session "
            f"finish — {len(non_daemon)} non-daemon thread(s) blocking shutdown. "
            "Thread tracebacks:\n"
        )
        sys.stderr.flush()
        faulthandler.dump_traceback()
        os._exit(exitstatus or 1)

    threading.Thread(target=force_exit_if_stalled, name="exit-hang-watchdog", daemon=True).start()


@pytest.fixture(autouse=True)
def _ensure_block_io_guard_uninstalled():
    """Guarantee the Tier 2 blocking-IO guard never leaks across tests.

    The guard patches process-global builtins/socket/os. A test that installs it and fails to
    restore — or whose async teardown races under xdist — would leave the patches active for later
    tests on the same worker, intercepting their I/O on the loop (== main) thread. Force-restore
    around every test so this process-global state can never leak between tests.
    """
    block_io_guard.uninstall()
    yield
    block_io_guard.uninstall()


@pytest.fixture(autouse=True)
def _propagate_hassette_logger() -> None:
    """Reset the "hassette" logger to propagating before each test so caplog can see its records.

    ``enable_basic_logging()`` leaves this process-global logger non-propagating and caplog reads
    the root logger, so the outcome of any caplog test would otherwise depend on which tests ran
    before it on the same worker. A test that needs ``propagate=False`` must set it from a
    function-scoped fixture: autouse fixtures run first within a scope, and a wider-scoped
    fixture would be overridden here.
    """
    logging.getLogger(HASSETTE_LOGGER_NAME).propagate = True


def build_websocket_config() -> WebSocketConfig:
    return WebSocketConfig(
        connection_timeout_seconds=5,
        heartbeat_interval_seconds=5,
    )


def build_lifecycle_config() -> LifecycleConfig:
    return LifecycleConfig(
        startup_timeout_seconds=10,
        run_sync_timeout_seconds=6,
        task_cancellation_timeout_seconds=5,
    )


def build_logging_config() -> LoggingConfig:
    return LoggingConfig(task_bucket="DEBUG")


def build_apps_config() -> AppsConfig:
    return AppsConfig(directory=TEST_APPS_PATH)


def build_web_api_config() -> WebApiConfig:
    return WebApiConfig(run=False)


def scratch_data_dir() -> Path:
    """Return this test process's scratch data dir, creating it on first use."""
    global _scratch_data_dir
    if _scratch_data_dir is None:
        _scratch_data_dir = Path(tempfile.mkdtemp(prefix="hassette_test_data_"))
        atexit.register(shutil.rmtree, _scratch_data_dir, ignore_errors=True)
    return _scratch_data_dir


class TestConfig(HassetteConfig):
    model_config = HassetteConfig.model_config.copy() | {
        "toml_file": TEST_TOML_FILE,
        "env_file": ENV_FILE,
    }

    token: SecretStr = SecretStr("test-token")
    data_dir: Path = Field(default_factory=scratch_data_dir)

    websocket: WebSocketConfig = Field(default_factory=build_websocket_config)
    lifecycle: LifecycleConfig = Field(default_factory=build_lifecycle_config)
    logging: LoggingConfig = Field(default_factory=build_logging_config)
    apps: AppsConfig = Field(default_factory=build_apps_config)
    web_api: WebApiConfig = Field(default_factory=build_web_api_config)

    def model_post_init(self, *args: Any) -> None:
        # override this to avoid values being set by defaults.py
        pass


@pytest.fixture(scope="session")
def test_config_class() -> type[HassetteConfig]:
    return TestConfig


@pytest.fixture(scope="session")
def test_config(unused_tcp_port_factory) -> HassetteConfig:
    port = unused_tcp_port_factory()

    tc = TestConfig(web_api=WebApiConfig(port=port))

    return tc


@pytest.fixture(scope="session")
def test_config_with_temp_path(tmp_path_factory: pytest.TempPathFactory) -> HassetteConfig:
    temp_dir = tmp_path_factory.mktemp("hassette_test_config")
    temp_path = Path(temp_dir)
    toml_path = temp_path / "hassette.toml"

    app_dir = temp_dir / "apps"
    app_dir.mkdir()

    toml_dict = {"hassette": {"dev_mode": True, "apps": {"directory": app_dir.as_posix()}}}

    toml_path.write_text(tomli_w.dumps(toml_dict), encoding="utf-8")

    class MyTestConfig(TestConfig):
        model_config = TestConfig.model_config.copy() | {"toml_file": [toml_path], "env_file": [ENV_FILE]}

    return MyTestConfig()


@pytest.fixture(scope="session")
def test_events_path() -> Path:
    """Provide the path to the test events directory."""
    return TEST_EVENTS_PATH


@pytest.fixture(scope="session")
def _migrated_db_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Run migrations once per pytest worker and return the migrated DB file path.

    Under xdist, each worker runs this independently — still a large win since each worker has
    many DB-heavy tests. Copying this file takes <1ms vs ~700ms for running migrations from
    scratch. Shared by both unit and integration suites: `run_migrations()` produces the same
    on-disk schema as booting a real `DatabaseService`, without the service lifecycle overhead.
    """
    tmpl_dir = tmp_path_factory.mktemp("db_template")
    db_path = tmpl_dir / "hassette.db"
    run_migrations(db_path)
    return db_path


@pytest.fixture
def env_file_path() -> Path:
    return ENV_FILE


@pytest.fixture(scope="session")
def apps_config_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Return a temporary hassette.toml populated with app definitions for app-centric tests.

    The template's paths are relative to its own directory; relative paths resolve against the file
    that sets them, so the copy gets them rewritten to absolute paths.
    """
    tmp_dir = tmp_path_factory.mktemp("hassette_apps")
    toml_path = tmp_dir / "hassette.toml"
    template = APPS_TOML_TEMPLATE.read_text(encoding="utf-8")
    assert '"../apps"' in template, f'{APPS_TOML_TEMPLATE} no longer spells its apps paths as "../apps"'
    toml_path.write_text(template.replace('"../apps"', f'"{TEST_APPS_PATH.as_posix()}"'), encoding="utf-8")
    return toml_path


@pytest.fixture(scope="session")
def test_config_with_apps(apps_config_file: Path) -> HassetteConfig:
    """Provide a HassetteConfig instance that loads apps from a temporary hassette.toml."""

    class AppsTestConfig(TestConfig):
        model_config = TestConfig.model_config.copy() | {
            "toml_file": [apps_config_file],
            "env_file": [ENV_FILE],
        }

    config = AppsTestConfig()

    return config


@pytest.fixture
def my_app_class() -> type:
    # house-lint: ignore-next[HSL002] - data.apps resolves via pytest's rootdir sys.path insertion, not at module load
    from data.apps.my_app import MyApp

    return MyApp


@pytest.fixture(autouse=True)
def _no_leaked_current_root():
    """Fail a test that leaves a different root current than it found.

    The current root is one process-wide slot (``hassette.context``), so a root a test makes current and never
    restores is seen by every later test on the same worker. Wider-scoped fixtures set the slot before this one
    reads it, so a module-scoped harness doesn't count as a leak.
    """
    before = hassette_context.try_get_hassette()
    yield
    after = hassette_context.try_get_hassette()
    if after is not before:
        pytest.fail(f"Test left {after!r} as the current root (it found {before!r}); restore it on exit")


@pytest.fixture(autouse=True)
def _isolate_registries():
    """Snapshot and restore the state-class catalog to prevent cross-test pollution.

    TypeRegistry is now a stable read-only global after import — no snapshot needed.
    """
    state_snap = snapshot_catalog()
    yield
    restore_catalog(state_snap)


@pytest.fixture
async def bucket(running_harness: "HassetteHarness") -> AsyncIterator[TaskBucket]:
    # Tasks already running at entry belong to the module-scoped harness (e.g. the
    # SyncExecutorService serve loop), not to this test — exclude them from the parachute.
    preexisting = asyncio.all_tasks()
    try:
        yield running_harness.task_bucket
    finally:
        # hard cleanup if a test forgot
        await running_harness.task_bucket.cancel_all()
        await asyncio.sleep(0)  # let cancellations propagate

        # last-resort parachute: fail if the test left anything running
        current = asyncio.current_task()
        leftovers = [t for t in asyncio.all_tasks() if t is not current and t not in preexisting and not t.done()]
        if leftovers:
            # cancel and wait briefly so the loop can unwind
            for t in leftovers:
                t.cancel()
            await asyncio.wait(leftovers, timeout=0.2)
            raise AssertionError(f"Leftover tasks after test: {[t.get_name() for t in leftovers]}")
