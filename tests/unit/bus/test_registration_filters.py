"""A listener registration lists the caller's filters one by one, named as a near-miss names them."""

from types import SimpleNamespace
from typing import TYPE_CHECKING, get_args

import pytest

from hassette.event_handling import accessors as A
from hassette.event_handling import dependencies as D
from hassette.event_handling import predicates as P
from hassette.event_handling.predicates import summarize_top_level
from hassette.exceptions import DependencyResolutionError
from tests.support.factories import make_bus_service_with_mock_executor

if TYPE_CHECKING:
    from hassette import Bus


def is_dark(_event: object) -> bool:
    return True


async def handler(_event: object) -> None:
    pass


async def test_filters_hold_what_the_caller_wrote_and_not_what_selects_the_events(bus: "Bus") -> None:
    subscription = bus.on_state_change("light.kitchen", handler=handler, changed_to="on", where=is_dark, name="n")
    listener = subscription.listener

    service, _ = make_bus_service_with_mock_executor(bus.hassette)
    registration = service.build_registration(listener)

    assert list(registration.filters) == [summarize_top_level(f) for f in listener.filters]
    assert len(registration.filters) == 2
    assert registration.filters[-1] == "is_dark"


def test_an_accessor_is_named_by_the_call_that_made_it() -> None:
    missing_data = SimpleNamespace(payload=SimpleNamespace())
    with pytest.raises(DependencyResolutionError, match=r"get_path\('payload\.data'\)"):
        get_args(D.EventData)[1].extractor(missing_data)
    assert P.ValueIs(A.get_attr_new("a"), 1).summarize().endswith("from get_attr_new('a')")
    assert "get_path('payload.data.command')" in summarize_top_level(
        P.ValueIs(A.get_path("payload.data.command"), "tv_popup")
    )
