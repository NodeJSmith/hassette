"""A test that hangs in an xdist worker ends the run promptly and shows what it was waiting for."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
HANG_TIMEOUT_SECONDS = 2
RUN_LIMIT_SECONDS = 45
"""Far above the few seconds the run takes; reached only if the run stalls after the worker dies."""

HUNG_ASYNC_TEST = """
import asyncio
import contextlib

@contextlib.asynccontextmanager
async def managed():
    await helper()
    yield

async def helper():
    never_set = asyncio.Event()
    await never_set.wait()  # stuck here

async def test_waits_forever():
    print("printed before the hang")
    async with managed():
        pass
"""

HUNG_SYNC_TEST = """
import threading

def blocks_forever():
    threading.Event().wait()

def test_waits_forever(capfdbinary):
    print("printed under a capture fixture")
    blocks_forever()
"""

PASSING_TESTS = """
import pytest

@pytest.mark.parametrize("n", range(5))
def test_passes(n): ...
"""


def run_in_workers(workspace: Path, hung_test: str) -> subprocess.CompletedProcess[str]:
    """Run ``hung_test`` beside passing tests, with the timeout and xdist options the nox test sessions use."""
    (workspace / "pytest.ini").write_text("[pytest]\nasyncio_mode = auto\n")
    (workspace / "test_hung.py").write_text(hung_test)
    # Work for the other worker to run, and to be waiting when the hung one dies.
    for name in ("a", "b", "c"):
        (workspace / f"test_{name}.py").write_text(PASSING_TESTS)

    # The outer run's options and coverage must not reach the inner one.
    inherited = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COVERAGE_"))}
    return subprocess.run(
        [
            *(sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "tests.worker_timeout_report"),
            *("-n", "2", "--dist", "loadscope", "--max-worker-restart", "0", "--tb=line"),
            *("--timeout", str(HANG_TIMEOUT_SECONDS), "--timeout-method", "thread"),
        ],
        cwd=workspace,
        env={**inherited, "PYTHONPATH": str(PROJECT_ROOT)},
        capture_output=True,
        text=True,
        timeout=RUN_LIMIT_SECONDS,
        check=False,
    )


@pytest.mark.integration
def test_a_hung_async_test_is_named_with_the_await_it_is_stuck_on(tmp_path: Path) -> None:
    result = run_in_workers(tmp_path, HUNG_ASYNC_TEST)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "FAILED test_hung.py::test_waits_forever" in result.stdout
    assert "Timeout: test_hung.py::test_waits_forever ran longer than 2s" in result.stderr
    # These lines appear only if the report follows the awaits past the test's own frame.
    assert "async with managed():" in result.stderr
    assert "await helper()" in result.stderr
    assert "await never_set.wait()  # stuck here" in result.stderr
    assert "printed before the hang" in result.stderr


@pytest.mark.integration
def test_a_hung_sync_test_is_named_with_the_function_it_is_stuck_in(tmp_path: Path) -> None:
    result = run_in_workers(tmp_path, HUNG_SYNC_TEST)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "Timeout: test_hung.py::test_waits_forever ran longer than 2s" in result.stderr
    assert "in blocks_forever" in result.stderr
    assert "printed under a capture fixture" in result.stderr


@pytest.mark.integration
def test_plugin_is_registered_for_every_run_by_conftest(pytestconfig: pytest.Config) -> None:
    """The tests above load the plugin with ``-p``, so they would still pass if conftest dropped it."""
    assert pytestconfig.pluginmanager.hasplugin("tests.worker_timeout_report")
