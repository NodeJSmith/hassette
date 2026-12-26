"""The startup precheck: every app is tried, each failure is logged, then one error is raised."""

import logging
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from hassette.app import precheck
from hassette.app.precheck import find_user_frame, log_compact_load_error, root_cause, run_apps_pre_check
from hassette.exceptions import AppPrecheckFailedError, CannotOverrideFinalError, UndefinedUserConfigError


def make_config(**enabled_by_name: bool) -> Any:
    manifests = {
        name: SimpleNamespace(display_name=name, enabled=enabled, app_dir=Path("/apps"))
        for name, enabled in enabled_by_name.items()
    }
    return SimpleNamespace(apps=SimpleNamespace(manifests=manifests))


def run_with_failures(config: Any, failures: dict[str, Exception]) -> tuple[list[str], bool]:
    """Run the precheck with each named app failing as given; returns the apps tried and whether it raised."""
    tried: list[str] = []

    def load(*, app_manifest: Any, config: Any) -> None:  # noqa: ARG001
        tried.append(app_manifest.display_name)
        if failure := failures.get(app_manifest.display_name):
            raise failure

    with patch.object(precheck, "load_app_class_from_manifest", side_effect=load):
        try:
            run_apps_pre_check(config)
        except AppPrecheckFailedError:
            return tried, True
    return tried, False


def test_disabled_apps_are_not_loaded() -> None:
    assert run_with_failures(make_config(on=True, off=False), {}) == (["on"], False)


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
    with caplog.at_level(logging.ERROR, logger=precheck.LOGGER.name):
        result = run_with_failures(make_config(bad=True, good=True), {"bad": failure})

    assert result == (["bad", "good"], True)
    assert expected in caplog.text


class TestRootCause:
    def test_returns_self_when_no_chain(self):
        exc = ValueError("direct")
        assert root_cause(exc) is exc

    def test_follows_explicit_cause_chain(self):
        inner = TypeError("root")
        outer = ValueError("wrapper")
        outer.__cause__ = inner
        assert root_cause(outer) is inner

    def test_follows_deep_cause_chain(self):
        a = TypeError("a")
        b = ValueError("b")
        c = RuntimeError("c")
        c.__cause__ = b
        b.__cause__ = a
        assert root_cause(c) is a

    def test_falls_back_to_context_when_no_cause(self):
        inner = TypeError("implicit")
        outer = ValueError("wrapper")
        outer.__context__ = inner
        assert root_cause(outer) is inner

    def test_cause_takes_priority_over_context(self):
        cause = TypeError("explicit cause")
        context = RuntimeError("implicit context")
        outer = ValueError("wrapper")
        outer.__cause__ = cause
        outer.__context__ = context
        assert root_cause(outer) is cause

    def test_does_not_override_deepest_cause_with_context(self):
        """After walking __cause__, __context__ on the deepest cause is ignored."""
        deepest_cause = TypeError("deepest cause")
        context_of_deepest = RuntimeError("context on deepest")
        deepest_cause.__context__ = context_of_deepest

        outer = ValueError("wrapper")
        outer.__cause__ = deepest_cause

        assert root_cause(outer) is deepest_cause

    def test_ignores_context_suppressed_by_raise_from_none(self):
        """``raise X from None`` hides the context, so the root cause is ``X`` itself."""
        with pytest.raises(ValueError, match="visible") as exc_info:
            raise_suppressing_context()
        assert root_cause(exc_info.value) is exc_info.value


class TestFindUserFrame:
    def test_prefers_frame_inside_app_dir(self, tmp_path: Path):
        app_file = tmp_path / "my_app.py"
        app_file.write_text("raise ValueError('boom')")

        try:
            exec(compile(app_file.read_text(), str(app_file), "exec"))
        except ValueError as exc:
            frame = find_user_frame(exc, tmp_path)
            assert frame is not None
            assert frame.filename == str(app_file)

    def test_returns_last_frame_as_fallback(self, tmp_path: Path):
        try:
            raise ValueError("boom")
        except ValueError as exc:
            frame = find_user_frame(exc, tmp_path)
            assert frame is not None
            assert frame.filename == __file__

    def test_returns_none_for_no_traceback(self, tmp_path: Path):
        exc = ValueError("no traceback")
        assert find_user_frame(exc, tmp_path) is None

    def test_skips_hassette_and_site_packages_frames(self, tmp_path: Path):
        try:
            raise ValueError("boom")
        except ValueError as exc:
            tb = traceback.extract_tb(exc.__traceback__)
            assert len(tb) > 0
            frame = find_user_frame(exc, tmp_path)
            assert frame is not None

    def test_picks_user_frame_under_hassette_named_dir_outside_app_dir(self, tmp_path: Path):
        helpers_dir = tmp_path / "hassette-apps"
        helpers_dir.mkdir()
        helper_file = helpers_dir / "helpers.py"
        helper_file.write_text("import json\njson.loads('{')\n")

        try:
            exec(compile(helper_file.read_text(), str(helper_file), "exec"))
        except ValueError as exc:
            frame = find_user_frame(exc, tmp_path / "apps")
            assert frame is not None
            assert frame.filename == str(helper_file)

    def test_logs_and_returns_none_when_frame_selection_fails(self, caplog: pytest.LogCaptureFixture):
        app_dir = MagicMock(spec=Path)
        app_dir.resolve.side_effect = OSError("unreadable app dir")

        with pytest.raises(ValueError, match="boom") as exc_info:
            raise ValueError("boom")

        assert find_user_frame(exc_info.value, app_dir) is None

        assert len(caplog.messages) == 1
        message = caplog.messages[0]
        assert message.startswith("Error selecting user frame: Traceback (most recent call last):\n")
        assert message.endswith("\nOSError: unreadable app dir")


class TestLogCompactLoadError:
    def test_logs_with_frame_info(self, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        app_file = tmp_path / "broken_app.py"
        app_file.write_text("raise ImportError('missing module')")

        manifest = MagicMock()
        manifest.display_name = "broken_app"
        manifest.app_dir = tmp_path

        try:
            exec(compile(app_file.read_text(), str(app_file), "exec"))
        except ImportError as exc:
            log_compact_load_error(manifest, exc)

        assert caplog.messages == [f"Failed to load app 'broken_app':\n\tImportError: missing module (at {app_file}:1)"]

    def test_logs_without_frame_info(self, caplog: pytest.LogCaptureFixture):
        manifest = MagicMock()
        manifest.display_name = "no_traceback_app"
        manifest.app_dir = Path("/nonexistent")

        exc = ImportError("missing module")
        log_compact_load_error(manifest, exc)

        assert caplog.messages == ["Failed to load app 'no_traceback_app':\nImportError: missing module"]


def raise_suppressing_context() -> None:
    try:
        raise RuntimeError("hidden")
    except RuntimeError:
        raise ValueError("visible") from None
