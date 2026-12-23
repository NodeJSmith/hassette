"""Tests for the project copy in the Docker entrypoint (``install_project`` in scripts/docker_start.sh).

The function's real source runs under the script's own shell options, with its uv steps stubbed out, so these need no
Docker image. A stub ``tar`` does the real copy, then exits with the code a test chooses.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKER_START_SH = REPO_ROOT / "scripts" / "docker_start.sh"
SCRIPT_TIMEOUT_SECS = 30

SHELL_OPTIONS = re.compile(r"^set -euo pipefail$", re.MULTILINE)
COPY_EXCLUDES = re.compile(r"^PROJECT_COPY_EXCLUDES=\(.*\)$", re.MULTILINE)
INSTALL_PROJECT = re.compile(r"^install_project\(\) \{\n.*?^\}$", re.MULTILINE | re.DOTALL)

INSTALL_COMPLETE = "project install: complete"
# What the stub tar prints whenever it exits non-zero, whichever code that is
STUB_TAR_STDERR = "tar: message from the stub"
GIT_HEAD = "ref: refs/heads/main\n"

# install_project's collaborators: the uv steps always succeed
STUBS = """
UV_EXPORT_TIMEOUT_SECS=1 UV_PROJECT_DEPS_TIMEOUT_SECS=1 UV_PROJECT_PACKAGE_TIMEOUT_SECS=1
log_phase() { echo "$1"; }
run_uv_install() { :; }
run_uv_pip_install_guarded() { :; }
"""

# READ_EXIT applies to the tar that reads the project (-cf), EXTRACT_EXIT to the one that writes the copy (-xf)
STUB_TAR = f"""#!/usr/bin/env bash
"$REAL_TAR" "$@" || exit
case " $* " in
    *" -cf "*) code="$READ_EXIT" ;;
    *) code="$EXTRACT_EXIT" ;;
esac
[ "$code" -eq 0 ] || echo "{STUB_TAR_STDERR}" >&2
exit "$code"
"""


def script_part(pattern: re.Pattern[str]) -> str:
    match = pattern.search(DOCKER_START_SH.read_text(encoding="utf-8"))
    assert match is not None, f"scripts/docker_start.sh has nothing matching {pattern.pattern!r}"
    return match.group(0)


def run_install_project(
    tmp_path: Path, *, read_exit: int = 0, extract_exit: int = 0
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run ``install_project`` on a small git project, returning (result, the temp root holding its build dir)."""
    project_dir = tmp_path / "project"
    (project_dir / ".git").mkdir(parents=True)
    (project_dir / ".git" / "HEAD").write_text(GIT_HEAD)

    real_tar = shutil.which("tar")
    assert real_tar is not None, "tar is not installed"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub_tar = bin_dir / "tar"
    stub_tar.write_text(STUB_TAR)
    stub_tar.chmod(0o755)

    tmp_root = tmp_path / "tmp"
    tmp_root.mkdir()
    script = "\n".join(
        [script_part(SHELL_OPTIONS), script_part(COPY_EXCLUDES), STUBS, script_part(INSTALL_PROJECT), "install_project"]
    )
    result = subprocess.run(
        ["bash", "-c", script],
        env={
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "REAL_TAR": real_tar,
            "READ_EXIT": str(read_exit),
            "EXTRACT_EXIT": str(extract_exit),
            "PROJECT_DIR": str(project_dir),
            "TMP_ROOT": str(tmp_root),
        },
        capture_output=True,
        text=True,
        timeout=SCRIPT_TIMEOUT_SECS,
    )
    return result, tmp_root


@pytest.mark.parametrize("read_exit", [pytest.param(0, id="clean"), pytest.param(1, id="changed_while_read")])
def test_copy_continues_on_a_clean_or_changed_read(tmp_path: Path, read_exit: int) -> None:
    """The reading tar's exit 1 (a file changed or vanished mid-read) doesn't end the script, and .git is copied."""
    result, tmp_root = run_install_project(tmp_path, read_exit=read_exit)

    assert result.returncode == 0, result.stderr
    assert INSTALL_COMPLETE in result.stdout
    assert [head.read_text() for head in tmp_root.glob("project-build.*/.git/HEAD")] == [GIT_HEAD]
    assert (STUB_TAR_STDERR in result.stderr) == (read_exit == 1)


@pytest.mark.parametrize(
    ("read_exit", "extract_exit"),
    [
        pytest.param(2, 0, id="read_error"),
        pytest.param(0, 1, id="extract_exit_1"),
        pytest.param(0, 2, id="extract_error"),
        pytest.param(1, 2, id="changed_file_and_extract_error"),
    ],
)
def test_copy_fails_the_start_on_any_other_tar_failure(tmp_path: Path, read_exit: int, extract_exit: int) -> None:
    result, _ = run_install_project(tmp_path, read_exit=read_exit, extract_exit=extract_exit)

    assert result.returncode != 0
    assert INSTALL_COMPLETE not in result.stdout
    assert STUB_TAR_STDERR in result.stderr
