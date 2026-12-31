"""Tests for the resource tracker pytest plugin, run in a pytest subprocess of its own.

A subprocess keeps the deliberate leaks out of this session's tracker, and its exit code is what CI acts on.
"""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests.support import resource_tracker

pytestmark = pytest.mark.integration

PROJECT_ROOT = Path(__file__).parents[2]
SUBPROCESS_TIMEOUT_SECONDS = 60

LEAKING_TEST = textwrap.dedent(
    """
    from concurrent.futures import ThreadPoolExecutor


    def test_leaks():
        ThreadPoolExecutor(max_workers=1)
    """
)

LATE_TEARDOWN_TEST = textwrap.dedent(
    """
    from concurrent.futures import ThreadPoolExecutor

    import pytest


    @pytest.fixture(scope="session", autouse=True)
    def executor():
        executor = ThreadPoolExecutor(max_workers=1)
        yield executor
        executor.shutdown()


    def test_passes(executor):
        assert executor is not None
    """
)

INTERRUPTED_LATE_TEARDOWN_TEST = LATE_TEARDOWN_TEST + "    raise KeyboardInterrupt\n"

INTERRUPTED_AND_LEAKING_TEST = textwrap.dedent(
    """
    from concurrent.futures import ThreadPoolExecutor


    def test_leaks_and_interrupts():
        ThreadPoolExecutor(max_workers=1)
        raise KeyboardInterrupt
    """
)


def run_pytest(tmp_path: Path, source: str, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run ``source`` as a test file in a fresh pytest that loads the tracker plugin but not this repo's conftest."""
    (tmp_path / "test_sample.py").write_text(source)
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    # The outer run's xdist, coverage and tracker settings must not reach the inner one.
    inherited = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PYTEST_", "COVERAGE_"))
        and k not in {resource_tracker.DISABLE_ENV_VAR, resource_tracker.REPORT_ONLY_ENV_VAR}
    }
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-p",
            resource_tracker.__name__,
            str(tmp_path),
            *args,
        ],
        cwd=tmp_path,
        env={**inherited, "PYTHONPATH": str(PROJECT_ROOT), **env},
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )


def test_plugin_is_registered_for_every_run_by_conftest(pytestconfig: pytest.Config) -> None:
    """The other tests load the plugin themselves, so they'd still pass if tests/conftest.py dropped it."""
    assert pytestconfig.pluginmanager.hasplugin(resource_tracker.__name__)


@pytest.mark.parametrize("args", [("-p", "no:xdist"), ("-n", "2")], ids=["single-process", "xdist"])
def test_leak_fails_a_session_whose_tests_all_passed(tmp_path: Path, args: tuple[str, ...]) -> None:
    result = run_pytest(tmp_path, LEAKING_TEST, *args)

    assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout + result.stderr
    assert "1 passed" in result.stdout
    assert "UNCLOSED: 1" in result.stdout
    assert "test_sample.py::test_leaks" in result.stdout


@pytest.mark.parametrize("args", [("-p", "no:xdist"), ("-n", "2")], ids=["single-process", "xdist"])
def test_resource_closed_in_session_fixture_teardown_is_not_a_leak(tmp_path: Path, args: tuple[str, ...]) -> None:
    result = run_pytest(tmp_path, LATE_TEARDOWN_TEST, *args)

    assert result.returncode == pytest.ExitCode.OK, result.stdout + result.stderr
    assert "RESOURCE LEAK REPORT" not in result.stdout


def test_report_only_prints_the_leak_without_failing(tmp_path: Path) -> None:
    result = run_pytest(tmp_path, LEAKING_TEST, **{resource_tracker.REPORT_ONLY_ENV_VAR: "1"})

    assert result.returncode == pytest.ExitCode.OK, result.stdout + result.stderr
    assert "UNCLOSED: 1" in result.stdout


def test_disabled_tracker_reports_nothing(tmp_path: Path) -> None:
    result = run_pytest(tmp_path, LEAKING_TEST, **{resource_tracker.DISABLE_ENV_VAR: "1"})

    assert result.returncode == pytest.ExitCode.OK, result.stdout + result.stderr
    assert "RESOURCE LEAK REPORT" not in result.stdout


@pytest.mark.parametrize("args", [("-p", "no:xdist"), ("-n", "2")], ids=["single-process", "xdist"])
def test_leak_keeps_the_status_of_an_interrupted_session(tmp_path: Path, args: tuple[str, ...]) -> None:
    result = run_pytest(tmp_path, INTERRUPTED_AND_LEAKING_TEST, *args)

    assert result.returncode == pytest.ExitCode.INTERRUPTED, result.stdout + result.stderr
    assert "UNCLOSED: 1" in result.stdout


@pytest.mark.parametrize("args", [("-p", "no:xdist"), ("-n", "2")], ids=["single-process", "xdist"])
def test_fixture_torn_down_after_an_interrupt_is_not_a_leak(tmp_path: Path, args: tuple[str, ...]) -> None:
    result = run_pytest(tmp_path, INTERRUPTED_LATE_TEARDOWN_TEST, *args)

    assert result.returncode == pytest.ExitCode.INTERRUPTED, result.stdout + result.stderr
    assert "RESOURCE LEAK REPORT" not in result.stdout
