"""Tests for runtime resolution of Event's annotations."""

from typing import get_type_hints

from hassette.events.base import Event
from hassette.types import Topic


def test_event_type_hints_resolve() -> None:
    assert get_type_hints(Event)["topic"] == Topic | str
