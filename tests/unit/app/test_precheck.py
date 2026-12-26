"""How the startup precheck reports app load failures: every app is tried, then one error is raised."""

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from hassette.exceptions import AppPrecheckFailedError, CannotOverrideFinalError, UndefinedUserConfigError
from hassette.utils import app_utils
from hassette.utils.app_utils import run_apps_pre_check


def make_config(**enabled_by_name: bool) -> Any:
    manifests = {
        name: SimpleNamespace(display_name=name, enabled=enabled, app_dir=Path("/apps"))
        for name, enabled in enabled_by_name.items()
    }
    return SimpleNamespace(apps=SimpleNamespace(manifests=manifests))


def run_with_failures(config: Any, failures: dict[str, Exception]) -> list[str]:
    """Run the precheck with each named app failing as given; returns the names it tried to load."""
    tried: list[str] = []

    def load(*, app_manifest: Any, config: Any) -> None:  # noqa: ARG001
        tried.append(app_manifest.display_name)
        if failure := failures.get(app_manifest.display_name):
            raise failure

    with patch.object(app_utils, "load_app_class_from_manifest", side_effect=load):
        try:
            run_apps_pre_check(config)
        except AppPrecheckFailedError:
            tried.append("raised")
    return tried


def test_disabled_apps_are_not_loaded() -> None:
    assert run_with_failures(make_config(on=True, off=False), {}) == ["on"]


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (CannotOverrideFinalError("cleanup", "Resource", "apps.bad"), "App bad: Class 'apps.bad' attempted"),
        (UndefinedUserConfigError("no config"), "Failed to load app 'bad' due to bad configuration: no config"),
        (ValueError("boom"), "Failed to load app 'bad':\n\tValueError: boom"),
    ],
)
def test_a_failure_is_logged_and_the_remaining_apps_are_still_tried(
    failure: Exception, expected: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger=app_utils.LOGGER.name):
        tried = run_with_failures(make_config(bad=True, good=True), {"bad": failure})

    assert tried == ["bad", "good", "raised"]
    assert expected in caplog.text
