"""Load the apps in ``examples/``, which aren't an importable package, for tests."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

EXAMPLES_DIR = Path(__file__).resolve().parents[2] / "examples"


def load_example_module(path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Import an example file under a private module name, registered in ``sys.modules`` for the test only."""
    module_name = f"hassette_examples.{path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered before exec so source inspection (used for config/annotation resolution) can find it.
    monkeypatch.setitem(sys.modules, module_name, module)
    spec.loader.exec_module(module)
    return module
