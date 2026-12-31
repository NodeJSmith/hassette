"""Pytest plugin that lets ``nox -s docs_snippets`` run the example code under ``docs/pages/``.

The session collects every snippet as a test module, so a snippet that can't be imported fails, and each ``test_``
function in one runs. This plugin supplies what a snippet expects from its reader's project (the fictional ``my_apps``
package and ``my_states`` module), leaves out the snippets that can't run here, and makes a handler fail where the
page says it does.
"""

import importlib.util
import sys
from collections.abc import Generator
from pathlib import Path
from types import ModuleType

import pytest

from hassette.models.states.catalog import restore_catalog, snapshot_catalog

DOCS_PAGES = Path(__file__).parents[2] / "docs" / "pages"
STAND_IN_APPS = Path(__file__).parent / "apps"

MY_APPS: dict[str, Path] = {
    "cat_feeder": DOCS_PAGES / "core-concepts/apps/snippets/integration_entities.py",
    "door_tracker": DOCS_PAGES / "testing/snippets/testing_door_tracker_app.py",
    "motion_lights": DOCS_PAGES / "testing/snippets/testing_motion_lights_app.py",
    "reminder": DOCS_PAGES / "testing/snippets/testing_reminder_app.py",
    "speaker_volume": DOCS_PAGES / "core-concepts/apps/snippets/integration_entities.py",
    "states": DOCS_PAGES / "core-concepts/states/snippets/custom-states/basic_custom_state.py",
    "vacation_mode": DOCS_PAGES / "core-concepts/api/snippets/managing-helpers/create_helper.py",
    "light_app": STAND_IN_APPS / "light_app.py",
    "slow_app": STAND_IN_APPS / "slow_app.py",
    "sync_app": STAND_IN_APPS / "sync_app.py",
    "thermostat": STAND_IN_APPS / "thermostat.py",
    "upstream_watcher": STAND_IN_APPS / "upstream_watcher.py",
}
"""``my_apps`` submodule → the file it loads: the docs' own version of the app where a page shows one."""

MY_STATES = DOCS_PAGES / "core-concepts/states/snippets/custom-states/adding_custom_attributes.py"
"""The file behind ``from .my_states import ...``, wherever a snippet writes that. Unrelated to ``my_apps.states``."""

APPDAEMON_SNIPPET = "shows AppDaemon code, and appdaemon isn't installed"
LINES_ONLY = "a few lines from inside a method or test, not a module"

EXCLUDED: dict[str, str] = {
    "migration/snippets/api_appdaemon_get_state.py": APPDAEMON_SNIPPET,
    "migration/snippets/api_appdaemon_logging.py": APPDAEMON_SNIPPET,
    "migration/snippets/api_appdaemon_set_state.py": APPDAEMON_SNIPPET,
    "migration/snippets/bus_appdaemon_event.py": APPDAEMON_SNIPPET,
    "migration/snippets/bus_appdaemon_state_change.py": APPDAEMON_SNIPPET,
    "migration/snippets/bus_cancel_appdaemon.py": APPDAEMON_SNIPPET,
    "migration/snippets/concepts_appdaemon_app.py": APPDAEMON_SNIPPET,
    "migration/snippets/config_appdaemon_access.py": APPDAEMON_SNIPPET,
    "migration/snippets/scheduler_appdaemon.py": APPDAEMON_SNIPPET,
    "migration/snippets/bus_name_correct.py": LINES_ONLY,
    "migration/snippets/bus_name_missing.py": LINES_ONLY,
    "migration/snippets/testing_api_recorder_get_calls.py": LINES_ONLY,
    "getting-started/docker/snippets/deps-app-using-package.py": "imports a third-party package to show installing it",
    "operating/snippets/embed_create_core.py": "starts Hassette when imported",
    "web-ui/snippets/python_client_basic.py": "calls a running Hassette when imported",
    "web-ui/snippets/python_client_parse.py": "reads a saved response file when imported",
    "web-ui/snippets/python_client_stream.py": "connects to a running Hassette when imported",
}
"""Snippet file under ``docs/pages`` → why it can't run here. Everything else must pass."""

FAILING_HANDLER_SNIPPETS = {
    "testing/snippets/testing_expected_failure.py",
    "testing/snippets/testing_failures_at_exit.py",
}
"""Snippets whose page has the reader suppose that the motion handler raises ``ValueError("bad state")``."""


FAILURE_HELP = """\
Each file under docs/pages must import on its own, and its tests must pass. To fix a failure above:
- An example that needs an app from the reader's project imports it from my_apps, and MY_APPS in
  tests/docs_snippets/plugin.py says which file each my_apps module loads.
- An example that can't run here goes in EXCLUDED in the same file, with the reason.
Run it locally with: uv run nox -s docs_snippets"""


def load_module(name: str, path: Path) -> ModuleType:
    """Import ``path`` as the module ``name``."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def pytest_configure() -> None:
    """Fail on a listed snippet that is gone, then make ``my_apps`` importable."""
    stale = [path for path in (*EXCLUDED, *FAILING_HANDLER_SNIPPETS) if not (DOCS_PAGES / path).exists()]
    if stale:
        raise pytest.UsageError(f"{__file__} names snippets that don't exist: {', '.join(stale)}")

    package = ModuleType("my_apps")
    package.__path__ = []
    sys.modules["my_apps"] = package
    catalog = snapshot_catalog()
    for name, path in MY_APPS.items():
        try:
            module = load_module(f"my_apps.{name}", path)
        except Exception as exc:  # whatever the file raises, name the file instead of ending in a pytest traceback
            raise pytest.UsageError(f"{path} (my_apps.{name}) can't be imported: {exc!r}") from exc
        setattr(package, name, module)
    restore_catalog(catalog)


def pytest_ignore_collect(collection_path: Path) -> bool | None:
    """Skip the excluded snippets."""
    return True if any(collection_path == DOCS_PAGES / path for path in EXCLUDED) else None


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(
    collector: pytest.Collector,
) -> Generator[None, pytest.CollectReport, pytest.CollectReport]:
    """Undo the state classes a snippet registers when it is imported.

    A snippet can define its own class for a domain such as ``light``. Left registered, it would replace Hassette's
    class in every other snippet's test. The snippet's own tests run without its classes too.
    """
    if not isinstance(collector, pytest.Module):
        return (yield)
    catalog = snapshot_catalog()
    try:
        return (yield)
    finally:
        restore_catalog(catalog)


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    """Say how to fix a failure, since pytest's own hints don't fit files that aren't written as test modules."""
    if terminalreporter.stats.get("failed") or terminalreporter.stats.get("error"):
        terminalreporter.section("docs examples")
        terminalreporter.write_line(FAILURE_HELP)


def pytest_pycollect_makemodule(module_path: Path) -> None:
    """Give a snippet that imports ``.my_states`` that module, in the package pytest imports the snippet into."""
    if "from .my_states import" in module_path.read_text(encoding="utf-8"):
        package = ".".join(module_path.parent.relative_to(DOCS_PAGES.parents[1]).parts)
        catalog = snapshot_catalog()
        load_module(f"{package}.my_states", MY_STATES)
        restore_catalog(catalog)


@pytest.fixture(autouse=True)
def failing_motion_handler(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make ``MotionLights``' handler raise in the snippets that say it does."""
    if request.path not in {DOCS_PAGES / path for path in FAILING_HANDLER_SNIPPETS}:
        return

    async def lights_on(_self: object) -> None:
        raise ValueError("bad state")

    monkeypatch.setattr(sys.modules["my_apps.motion_lights"].MotionLights, "lights_on", lights_on)
