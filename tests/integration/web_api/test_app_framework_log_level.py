"""The Config tab's default for ``framework_log_level`` covers every framework logger an app owns."""

from collections.abc import Iterator

import pytest

from hassette import App, AppConfig
from hassette.config.models import LoggingConfig
from hassette.resources.base import Resource
from hassette.testing import AppTestHarness
from hassette.web.routes.apps import hassette_defaults_for

LEVEL_FIELDS = sorted(
    name
    for name, value in LoggingConfig(log_level="INFO").model_dump().items()
    if value == "INFO" and name not in ("log_level", "apps")
)


class PlainApp(App[AppConfig]):
    pass


def owned_by(resource: Resource) -> Iterator[Resource]:
    """Every resource under this one. A task bucket is an attribute, not one of the children."""
    yield resource.task_bucket
    for child in resource.children:
        yield child
        yield from owned_by(child)


async def test_framework_log_level_default_covers_everything_an_app_owns(monkeypatch: pytest.MonkeyPatch) -> None:
    async with AppTestHarness(PlainApp, config={"instance_name": "plain"}) as harness:
        config = harness.app.hassette.config
        used: set[str] = set()
        counted: set[str] = set()
        for field in LEVEL_FIELDS:
            monkeypatch.setattr(config, "logging", LoggingConfig.model_validate({"log_level": "INFO", field: "DEBUG"}))
            if any(child.config_log_level == "DEBUG" for child in owned_by(harness.app)):
                used.add(field)
            if hassette_defaults_for(config)["framework_log_level"] is None:
                counted.add(field)

    assert used
    assert counted == used
