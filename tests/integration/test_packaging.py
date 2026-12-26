"""Verify that built wheels include the SPA frontend assets."""

import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SPA_DIR = Path("src", "hassette", "web", "static", "spa")

BUILD_INPUTS = ("pyproject.toml", "README.md", "LICENSE")
"""Files the wheel build reads besides ``src/``."""

STUB_FILES = ("index.html", "assets/index-abc123.js", "assets/index-abc123.css")


@pytest.fixture
def project_copy(tmp_path: Path) -> Path:
    """A copy of what the wheel build reads, with a stub SPA so packaging is testable without Node.

    A copy because the stub would otherwise replace the checkout's own SPA build, and apps started by tests
    running in parallel would try to serve it.
    """
    project = tmp_path / "project"
    shutil.copytree(PROJECT_ROOT / "src", project / "src", ignore=shutil.ignore_patterns("__pycache__", "spa"))
    for name in BUILD_INPUTS:
        shutil.copy(PROJECT_ROOT / name, project / name)
    for relative in STUB_FILES:
        stub = project / SPA_DIR / relative
        stub.parent.mkdir(parents=True, exist_ok=True)
        stub.write_text("stub")
    return project


@pytest.mark.integration
def test_wheel_contains_spa_assets(project_copy: Path, tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    build = subprocess.run(
        ["uv", "build", "--out-dir", str(dist)],  # as the release does: the wheel is built from the sdist
        cwd=str(project_copy),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert build.returncode == 0, f"uv build failed:\n{build.stderr}"

    check = subprocess.run(
        ["uv", "run", "./tools/release/check_wheel_spa.py", "--dist-dir", str(dist)],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert check.returncode == 0, f"SPA check failed:\n{check.stderr}"
