"""Tests for runtime-detection helpers in ``hassette.config.helpers``."""

import pytest

from hassette.config.helpers import is_addon_runtime, is_json_object


class TestIsAddonRuntime:
    def test_addon_value_is_detected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HASSETTE_DOCKER_RUNTIME", "addon")
        assert is_addon_runtime() is True

    def test_unset_is_not_addon(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("HASSETTE_DOCKER_RUNTIME", raising=False)
        assert is_addon_runtime() is False

    def test_other_runtime_is_not_addon(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HASSETTE_DOCKER_RUNTIME", "docker")
        assert is_addon_runtime() is False


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ('{"filename": "my_app.py"}', True),
        ("{}", True),
        ("[1, 2]", False),
        ('"text"', False),
        ("not json", False),
        ("", False),
        (None, False),
    ],
)
def test_is_json_object(value: str | None, expected: bool) -> None:
    assert is_json_object(value) is expected
