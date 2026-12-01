"""Pin the export surface of hassette's public packages and the exception hierarchy."""

import inspect

import pytest

import hassette
from hassette import config, const, events, exceptions, types
from hassette.config.models import BlockingIODetectionConfig
from hassette.const.misc import FalseySentinel
from hassette.events.hass.hass import TypedStateChangeEvent, TypedStateChangePayload
from hassette.exceptions import HassetteError, HassetteNotInitializedError
from hassette.types.enums import BlockingIOBehavior, ForgottenAwaitBehavior


@pytest.mark.parametrize(
    ("module", "name", "expected"),
    [
        (events, "TypedStateChangeEvent", TypedStateChangeEvent),
        (events, "TypedStateChangePayload", TypedStateChangePayload),
        (hassette, "TypedStateChangeEvent", TypedStateChangeEvent),
        (hassette, "TypedStateChangePayload", TypedStateChangePayload),
        (const, "FalseySentinel", FalseySentinel),
        (hassette, "FalseySentinel", FalseySentinel),
        (types, "BlockingIOBehavior", BlockingIOBehavior),
        (types, "ForgottenAwaitBehavior", ForgottenAwaitBehavior),
        (config, "BlockingIODetectionConfig", BlockingIODetectionConfig),
    ],
)
def test_symbol_exported(module: object, name: str, expected: object) -> None:
    """The symbol is listed in the package's ``__all__`` and resolves to the canonical object."""
    assert name in module.__all__  # pyright: ignore[reportAttributeAccessIssue]
    assert getattr(module, name) is expected


def test_exceptions_all_lists_every_public_exception() -> None:
    """``hassette.exceptions.__all__`` names exactly the exception and warning classes its submodules define."""
    defined = {
        name
        for name, member in vars(exceptions).items()
        if inspect.isclass(member)
        and issubclass(member, BaseException)
        and member.__module__.startswith(f"{exceptions.__name__}.")
        and not name.startswith("_")
    }
    assert set(exceptions.__all__) == defined


def test_hassette_not_initialized_error_is_hassette_error() -> None:
    """``except HassetteError`` catches it, and ``except RuntimeError`` still does."""
    err = HassetteNotInitializedError("x")
    assert isinstance(err, HassetteError)
    assert isinstance(err, RuntimeError)
