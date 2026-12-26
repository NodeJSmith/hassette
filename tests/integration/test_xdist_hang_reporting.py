"""Verify that a hung test in an xdist worker fails the run promptly and is named in its output.

Runs a throwaway suite with a deliberately hung test under the same options as the parallel nox sessions
(``xdist_hang_args`` in ``noxfile.py``), only with a shorter limit.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from noxfile import STACK_DUMP_LEAD_SECONDS, xdist_hang_args

# Leaves 2 seconds before the stack dump, enough for the passing tests.
SHORT_HANG_TIMEOUT_SECONDS: int = STACK_DUMP_LEAD_SECONDS + 2
# Far above a healthy run of the suite below, so hitting it means the run stalled after the worker died.
SUBPROCESS_TIMEOUT_SECONDS: int = 45

# The test after the hung one matters: with worker restarts allowed, a worker that dies with work
# still pending is what leaves the loadscope scheduler waiting forever.
HANGING_TESTS: str = """\
import threading


def test_hangs():
    threading.Event().wait()


def test_after_the_hang():
    pass
"""

PASSING_TESTS: str = """\
def test_passes():
    pass
"""


@pytest.mark.integration
def test_hung_test_is_named_and_ends_the_run(tmp_path: Path) -> None:
    (tmp_path / "test_hanging.py").write_text(HANGING_TESTS)
    # More modules than the two workers, so xdist has work to hand out besides the hung module.
    for index in range(3):
        (tmp_path / f"test_passing_{index}.py").write_text(PASSING_TESTS)

    # This suite may itself run in an xdist worker under coverage; neither may leak into the nested run.
    env = {name: value for name, value in os.environ.items() if not name.startswith(("PYTEST_", "COVERAGE_"))}
    proc = subprocess.run(
        [
            *(sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "no:randomly"),
            *("-n", "2", "--dist", "loadscope", "--tb=line"),
            *xdist_hang_args(SHORT_HANG_TIMEOUT_SECONDS),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )

    output = f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert proc.returncode == pytest.ExitCode.TESTS_FAILED, output
    assert "FAILED test_hanging.py::test_hangs" in proc.stdout, output
    assert "in test_hangs" in proc.stderr, f"no thread stacks from the hung worker\n{output}"
