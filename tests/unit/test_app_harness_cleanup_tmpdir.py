"""``cleanup_tmpdir`` reports a data directory it can't remove instead of hiding it."""

import logging
from pathlib import Path

import pytest

from hassette.testing.app_harness import cleanup_tmpdir


def test_unremovable_path_logs_a_warning_and_does_not_raise(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    missing = tmp_path / "already-gone"

    with caplog.at_level(logging.WARNING, logger="hassette.testing.app_harness"):
        cleanup_tmpdir(missing)

    assert any(str(missing) in record.getMessage() for record in caplog.records)


def test_removes_the_directory(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    (data_dir / "nested").mkdir(parents=True)

    cleanup_tmpdir(data_dir)

    assert not data_dir.exists()
