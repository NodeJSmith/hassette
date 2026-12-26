"""Shared fixtures and helpers for the AppFactory tests in this directory."""

from collections.abc import Mapping
from typing import cast
from unittest.mock import Mock

import pytest

from hassette import App, AppConfig
from hassette.core.app_lifecycle.factory import AppFactory
from hassette.core.app_lifecycle.registry import AppRegistry


def make_app_class(config_cls: type[AppConfig] = AppConfig, **kwargs) -> Mock:
    """A mock App class with a real config class, so config validation runs for real.

    Each instance it builds is a Mock App named by the validated config, as a real ``App`` is.
    """

    def build(*, app_config: AppConfig, **_: object) -> Mock:
        return Mock(instance_name=app_config.instance_name)

    return Mock(app_config_cls=config_cls, side_effect=build, **kwargs)


class RunningApp:
    """A real class standing in for a live instance's App class, so the factory can build from ``type(instance)``."""

    app_config_cls = AppConfig

    def __init__(self, *, app_config: AppConfig, app_manifest: object = None, **_: object) -> None:
        self.instance_name = app_config.instance_name
        self.app_manifest = app_manifest


def running_app(instance_name: str, manifest: object) -> RunningApp:
    """A live instance built from ``manifest``; new instances of its app key get ``RunningApp``."""
    return RunningApp(app_config=AppConfig(instance_name=instance_name), app_manifest=manifest)


def created_names(results: Mapping[str, object]) -> list[str]:
    """The names the factory built an ``App`` for, in creation order."""
    return [name for name, result in results.items() if not isinstance(result, Exception)]


def failures(results: Mapping[str, object]) -> dict[str, Exception]:
    """The names the factory returned an exception for, with the exception."""
    return {name: result for name, result in results.items() if isinstance(result, Exception)}


def as_app_class(mock_app_class: Mock) -> type[App[AppConfig]]:
    """Present a mock App class where ``create_single_instance`` expects a real one."""
    return cast("type[App[AppConfig]]", mock_app_class)


@pytest.fixture
def mock_hassette():
    """Create a mock Hassette instance."""
    return Mock()


@pytest.fixture
def mock_registry() -> Mock:
    """Create a mock AppRegistry instance. The factory only reads it: a status write fails the test."""
    registry = Mock(spec=AppRegistry)
    registry.set_status = Mock(side_effect=AssertionError("AppFactory must not write app status"))
    registry.get = Mock(return_value=None)
    registry.get_live_apps = Mock(return_value={})
    registry.refusal_reason = Mock(return_value=None)
    registry.is_debug_captured = Mock(return_value=False)
    return registry


@pytest.fixture
def mock_manifest():
    """Create a mock AppManifest instance."""
    manifest = Mock()
    manifest.full_path = "/path/to/app.py"
    manifest.class_name = "TestApp"
    manifest.display_name = "test_app"
    manifest.app_config = {"instance_name": "test_instance"}
    return manifest


def flag_names(mock_registry: Mock, *flagged: str) -> None:
    """Make ``mock_registry`` refuse each name in ``flagged``, with the refusal text ``refused <name>``."""
    mock_registry.refusal_reason = Mock(side_effect=lambda _key, name: f"refused {name}" if name in flagged else None)


@pytest.fixture
def factory(mock_hassette, mock_registry):
    """Create an AppFactory instance with mocked dependencies."""
    return AppFactory(mock_hassette, mock_registry)
