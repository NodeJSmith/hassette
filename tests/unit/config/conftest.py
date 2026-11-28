from pathlib import Path

import pytest


@pytest.fixture
def cfg(tmp_path: Path) -> Path:
    """An empty config directory for tests that write their own ``hassette.toml``."""
    path = tmp_path / "cfg"
    path.mkdir()
    return path
