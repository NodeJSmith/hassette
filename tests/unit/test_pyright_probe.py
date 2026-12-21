"""Pyright probe assertions: probes under tests/pyright_probes that must type-check cleanly.

Each probe is checked with the dedicated tests/pyright_probes/pyrightconfig.json, which is
excluded from the main pyright run, so a typing regression in the public API surfaces here.
"""

import subprocess
import sys
from pathlib import Path

WORKTREE_ROOT = Path(__file__).resolve().parents[2]
PROBE_DIR = WORKTREE_ROOT / "tests" / "pyright_probes"
HARNESS_TYPE_PROBE_FILE = PROBE_DIR / "harness_typing_probe.py"
STORE_GET_PROBE_FILE = PROBE_DIR / "store_get_typing_probe.py"
CALL_SERVICE_TARGET_PROBE_FILE = PROBE_DIR / "call_service_target_probe.py"


def run_clean_probe(probe_file: Path) -> tuple[int, str]:
    """Run pyright on a probe expected to type-check cleanly; return (exit code, combined output)."""
    result = subprocess.run(
        [sys.executable, "-m", "pyright", "--project", str(PROBE_DIR), str(probe_file)],
        capture_output=True,
        text=True,
        cwd=str(WORKTREE_ROOT),
        timeout=120,
    )
    return result.returncode, result.stdout + result.stderr


def test_pyright_harness_probe_preserves_concrete_app_type() -> None:
    """Pyright accepts concrete AppTestHarness and harness.app type assertions."""
    returncode, output = run_clean_probe(HARNESS_TYPE_PROBE_FILE)
    assert returncode == 0, f"AppTestHarness typing probe failed:\n{output}"


def test_pyright_store_get_probe_narrows_only_scalar_defaults() -> None:
    """Pyright narrows store reads to ``type=``, or to a scalar default or creator; else ``JsonValue``."""
    returncode, output = run_clean_probe(STORE_GET_PROBE_FILE)
    assert returncode == 0, f"Store get() typing probe failed:\n{output}"


def test_pyright_call_service_accepts_mixed_target() -> None:
    """Pyright accepts a ``target`` mixing a single ID with a list of IDs (#2831)."""
    returncode, output = run_clean_probe(CALL_SERVICE_TARGET_PROBE_FILE)
    assert returncode == 0, f"call_service target typing probe failed:\n{output}"
