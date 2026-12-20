"""An app is always a top-level resource: ``App.__init__`` takes no ``parent``."""

import pytest

from hassette import App, AppConfig
from tests.support.factories import make_bare_app
from tests.support.mock_hassette import make_mock_hassette


def test_app_has_no_parent() -> None:
    assert make_bare_app().parent is None


def test_app_rejects_parent_argument() -> None:
    hassette = make_mock_hassette(sealed=False)
    with pytest.raises(TypeError, match="parent"):
        App(hassette, app_config=AppConfig(instance_name="kitchen"), app_key="kitchen_lights", parent=hassette)  # pyright: ignore[reportCallIssue]
