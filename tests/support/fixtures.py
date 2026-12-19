import json
import os
import random
from collections.abc import Iterator
from logging import getLogger
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import tomli_w

from hassette.core import file_watcher as file_watcher_module
from hassette.core.startup_tasks import run_startup_tasks
from hassette.core.sync_executor import SyncExecutor
from hassette.events import AnyEvent, HassStateDict, RawStateChangeEvent, create_event_from_hass
from hassette.testing import HassetteHarness, build_harness
from hassette.testing.config import TEST_SYNC_EXECUTOR_SHUTDOWN_TIMEOUT_SECONDS
from tests.support.factories import make_sync_executor

LOGGER = getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from hassette import Api, HassetteConfig
    from hassette.events.hass.raw import HassEventEnvelopeDict
    from hassette.testing._server import SimpleTestServer


async def _run_module_harness(harness: HassetteHarness) -> "AsyncIterator[HassetteHarness]":
    """Run *harness* for a module-scoped fixture, then stop it and reload its config.

    pytest-asyncio resumes the teardown in a different Task from the setup; the harness's stop runs from any Task.
    """
    async with build_harness(harness) as started:
        yield started


@pytest.fixture(scope="module")
def hassette_harness(
    unused_tcp_port_factory,
) -> "Callable[[HassetteConfig], HassetteHarness]":
    """Factory fixture that creates a HassetteHarness with a fresh TCP port.

    Returns a factory that accepts a config and returns a bare harness
    ready for builder-method chaining and use as an async context manager.
    """

    def _factory(config: "HassetteConfig") -> HassetteHarness:
        return HassetteHarness(config, unused_tcp_port=unused_tcp_port_factory())

    return _factory


@pytest.fixture(scope="module")
async def hassette_with_sync_executor(
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
    test_config: "HassetteConfig",
) -> "AsyncIterator[HassetteHarness]":
    """A running harness, for tests that dispatch a sync handler through the root's task bucket."""
    async for harness in _run_module_harness(hassette_harness(test_config)):
        yield harness


@pytest.fixture
def sync_executor() -> Iterator[SyncExecutor]:
    """Standalone SyncExecutor with a real thread pool for tests that need run_in_thread."""
    executor = make_sync_executor()
    try:
        yield executor
    finally:
        executor.shutdown_pool(timeout=TEST_SYNC_EXECUTOR_SHUTDOWN_TIMEOUT_SECONDS)


@pytest.fixture(scope="module")
async def hassette_with_bus(
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
    test_config: "HassetteConfig",
) -> "AsyncIterator[HassetteHarness]":
    async for harness in _run_module_harness(hassette_harness(test_config)):
        yield harness


@pytest.fixture(scope="module")
async def hassette_with_mock_api(
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
    test_config: "HassetteConfig",
) -> "AsyncIterator[tuple[Api, SimpleTestServer]]":
    async with hassette_harness(test_config).with_api_mock() as harness:
        assert harness.api_mock is not None
        yield harness.hassette.api, harness.api_mock


@pytest.fixture(scope="module")
async def hassette_with_scheduler(
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
    test_config: "HassetteConfig",
) -> "AsyncIterator[HassetteHarness]":
    async for harness in _run_module_harness(hassette_harness(test_config)):
        yield harness


@pytest.fixture(scope="module")
async def hassette_with_file_watcher(
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
    test_config_class: "type[HassetteConfig]",
    tmp_path_factory: pytest.TempPathFactory,
) -> "AsyncIterator[HassetteHarness]":
    """Harness with the file watcher running against a config tree this module owns.

    Tests here change watched paths to trigger events, so every watched path lives under a temp dir:
    writing into shared ``tests/data`` races other xdist workers and sessions doing the same, and
    leaves the working tree dirty.
    """
    root = tmp_path_factory.mktemp("file_watcher")
    apps_dir = root / "apps"
    apps_dir.mkdir()
    toml_path = root / "hassette.toml"
    toml_path.write_text(tomli_w.dumps({"hassette": {"apps": {"directory": apps_dir.as_posix()}}}), encoding="utf-8")

    class FileWatcherTestConfig(test_config_class):
        model_config = test_config_class.model_config.copy() | {"toml_file": [toml_path], "env_file": []}

    config = FileWatcherTestConfig()
    with patch.multiple(file_watcher_module, DEBOUNCE_MILLISECONDS=1, STEP_MILLISECONDS=5):
        async for harness in _run_module_harness(hassette_harness(config).with_file_watcher().with_api_mock()):
            yield harness


@pytest.fixture(scope="module")
async def hassette_with_app_handler(
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
    test_config_with_apps,
) -> "AsyncIterator[HassetteHarness]":
    async for harness in _run_module_harness(hassette_harness(test_config_with_apps)):
        yield harness


@pytest.fixture
async def hassette_with_app_handler_custom_config(
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
    test_config_with_temp_path: "HassetteConfig",
) -> "AsyncIterator[HassetteHarness]":
    async with hassette_harness(test_config_with_temp_path) as harness:
        yield harness


@pytest.fixture(scope="module")
async def hassette_with_state_proxy(
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
    test_config: "HassetteConfig",
) -> "AsyncIterator[HassetteHarness]":
    """Module-scoped HassetteHarness fixture for state-proxy tests.

    Uses module scope for 5-10x performance improvement.
    State is reset between tests by the autouse cleanup_harness fixture.
    """
    async for harness in _run_module_harness(hassette_harness(test_config)):
        yield harness


@pytest.fixture(scope="module")
async def hassette_with_state_registry(
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
    test_config: "HassetteConfig",
) -> "AsyncIterator[HassetteHarness]":
    async for harness in _run_module_harness(hassette_harness(test_config)):
        yield harness


def _load_and_shuffle_events(path: Path) -> list[AnyEvent]:
    """Load events from a JSONL file and shuffle with a seeded RNG."""
    events = []
    with open(path) as f:
        for line in f:
            if line.strip():
                line = line.strip().rstrip(",")
                envelope: HassEventEnvelopeDict = json.loads(line)
                events.append(create_event_from_hass(envelope))

    seed = int.from_bytes(os.urandom(8))
    LOGGER.info("Event shuffle seed for %s: %d", path.name, seed)
    rng = random.Random(seed)
    rng.shuffle(events)
    return events


@pytest.fixture(scope="session")
def state_change_events(test_events_path: Path) -> list[RawStateChangeEvent]:
    """Load state change events from test data file."""
    events = _load_and_shuffle_events(test_events_path / "state_change_events.jsonl")
    return [e for e in events if isinstance(e, RawStateChangeEvent)]


@pytest.fixture(scope="session")
def state_change_events_with_new_state(
    state_change_events: list[RawStateChangeEvent],
) -> list[RawStateChangeEvent]:
    """Filter state change events to only those with a new state."""
    return [e for e in state_change_events if e.payload.data.new_state is not None]


@pytest.fixture(scope="session")
def state_change_events_with_old_state(
    state_change_events: list[RawStateChangeEvent],
) -> list[RawStateChangeEvent]:
    """Filter state change events to only those with an old state."""
    return [e for e in state_change_events if e.payload.data.old_state is not None]


@pytest.fixture(scope="session")
def state_change_events_with_both_states(
    state_change_events: list[RawStateChangeEvent],
) -> list[RawStateChangeEvent]:
    """Filter state change events to only those with both old and new states."""
    return [
        e for e in state_change_events if e.payload.data.old_state is not None and e.payload.data.new_state is not None
    ]


@pytest.fixture(scope="session")
def other_events(test_events_path: Path) -> list[AnyEvent]:
    """Load other events from test data file."""
    return _load_and_shuffle_events(test_events_path / "other_events.jsonl")


@pytest.fixture(scope="session")
def all_events(
    state_change_events: list[RawStateChangeEvent],
    other_events: list[AnyEvent],
) -> list[AnyEvent]:
    """Combine all events into a single list."""
    return state_change_events + other_events


@pytest.fixture(scope="session")
def hass_state_dicts(state_change_events: list[RawStateChangeEvent]) -> list[HassStateDict]:
    """Extract raw state dictionaries from state change events."""
    states: list[HassStateDict] = []
    for event in state_change_events:
        if event.payload.data.new_state:
            states.append(event.payload.data.new_state)

        if event.payload.data.old_state:
            states.append(event.payload.data.old_state)
    return states


def run_hassette_startup_tasks(config: "HassetteConfig") -> None:
    """Run Hassette's one-time startup tasks without building a root."""
    run_startup_tasks(config, getLogger("hassette"))
