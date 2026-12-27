"""Shared fixtures and helpers for the AppFactory tests in this directory."""

from collections.abc import Mapping
from typing import cast
from unittest.mock import Mock

import pytest

from hassette import App, AppConfig
from hassette.core.app_lifecycle.factory import AppFactory
from hassette.core.app_lifecycle.registry import AppRegistry
from hassette.schemas.app_config_shape import normalize_app_config


def make_app_class(config_cls: type[AppConfig] = AppConfig, **kwargs) -> Mock:
    """A mock App class with a real config class, so config validation runs for real.

    Each instance it builds is a Mock App named by the validated config, as a real ``App`` is.
    """

    def build(*, app_config: AppConfig, **_: object) -> Mock:
        return Mock(instance_name=app_config.instance_name)

    return Mock(app_config_cls=config_cls, side_effect=build, **kwargs)


def configured(manifest: Mock) -> list[str]:
    """Every instance name ``manifest`` configures."""
    return [config["instance_name"] for config in normalize_app_config(manifest.app_config)]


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


@pytest.fixture
def factory(mock_hassette, mock_registry):
    """Create an AppFactory instance with mocked dependencies."""
    return AppFactory(mock_hassette, mock_registry)
