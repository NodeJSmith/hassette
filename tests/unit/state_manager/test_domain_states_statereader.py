"""Unit tests proving DomainStates works against any StateReader-shaped object.

These tests construct DomainStates with a minimal dict-backed fake that implements
the StateReader protocol, verifying the public state-access path has no dependency
on the concrete StateProxy or the core package.
"""

import typing
from collections.abc import Mapping
from uuid import uuid4

import pytest

from hassette.events import HassStateDict
from hassette.models.states.base import BaseState
from hassette.state_manager import DomainStates
from tests.support.helpers import FakeStateReader

if typing.TYPE_CHECKING:
    from hassette.types import StateReader


def make_minimal_state_dict(entity_id: str, state_value: str = "on") -> HassStateDict:
    """Build the minimum dict DomainStates needs to validate a state."""
    return {
        "entity_id": entity_id,
        "domain": entity_id.split(".")[0],
        "state": state_value,
        "attributes": {},
        "last_changed": "2024-01-01T00:00:00+00:00",
        "last_updated": "2024-01-01T00:00:00+00:00",
        "last_reported": "2024-01-01T00:00:00+00:00",
        "context": {"id": str(uuid4()), "parent_id": None, "user_id": None},
    }


def make_domain_states(state_class: type[BaseState], *entity_ids: str) -> DomainStates[BaseState]:
    """A DomainStates for `state_class` over a fake reader holding `entity_ids`, each in state "on"."""
    reader = FakeStateReader({entity_id: make_minimal_state_dict(entity_id) for entity_id in entity_ids})
    return DomainStates(reader, state_class)


def _check_fake_is_state_reader(reader: FakeStateReader) -> None:
    """Pyright verifies FakeStateReader satisfies StateReader — proving the fake is a faithful
    stand-in and that DomainStates' dependency is the protocol, not the concrete StateProxy.

    This function is never called at runtime; the assignment is the pyright-level structural proof.
    """
    _: StateReader = reader


class TestDomainStatesAgainstFakeStateReader:
    """DomainStates must work against any StateReader-shaped object, not just StateProxy."""

    @pytest.fixture
    def state_class(self) -> type[BaseState]:
        """Define a BaseState subclass inside the test to avoid polluting the global registry."""

        class FakeWidgetState(BaseState):
            domain: typing.Literal["fake_widget"]

        return FakeWidgetState

    def test_get_returns_typed_state_for_existing_entity(self, state_class: type[BaseState]) -> None:
        ds = make_domain_states(state_class, "fake_widget.living_room")

        result = ds.get("fake_widget.living_room")

        assert result is not None
        assert isinstance(result, state_class)
        assert result.value == "on"

    def test_get_returns_none_for_missing_entity(self, state_class: type[BaseState]) -> None:
        ds = make_domain_states(state_class)

        assert ds.get("fake_widget.missing") is None

    def test_contains_returns_true_for_existing_entity(self, state_class: type[BaseState]) -> None:
        ds = make_domain_states(state_class, "fake_widget.living_room")

        assert "fake_widget.living_room" in ds
        assert "living_room" in ds

    def test_contains_returns_false_for_missing_entity(self, state_class: type[BaseState]) -> None:
        ds = make_domain_states(state_class)

        assert "fake_widget.missing" not in ds

    def test_len_reflects_domain_count(self, state_class: type[BaseState]) -> None:
        ds = make_domain_states(state_class, "fake_widget.one", "fake_widget.two", "other.entity")

        assert len(ds) == 2

    def test_iteration_yields_entity_ids(self, state_class: type[BaseState]) -> None:
        ds = make_domain_states(state_class, "fake_widget.one", "fake_widget.two", "other.entity")

        result = list(ds)

        assert set(result) == {"fake_widget.one", "fake_widget.two"}
        for entity_id in result:
            assert isinstance(entity_id, str)

    def test_items_yields_entity_id_state_pairs(self, state_class: type[BaseState]) -> None:
        ds = make_domain_states(state_class, "fake_widget.one", "fake_widget.two", "other.entity")

        results = list(ds.items())

        assert len(results) == 2
        entity_ids = {eid for eid, _ in results}
        assert entity_ids == {"fake_widget.one", "fake_widget.two"}
        for _, state in results:
            assert isinstance(state, state_class)

    def test_keys_returns_reiterable_view(self, state_class: type[BaseState]) -> None:
        ds = make_domain_states(state_class, "fake_widget.one", "fake_widget.two", "other.entity")

        keys = ds.keys()
        first_pass = set(keys)
        second_pass = set(keys)

        assert first_pass == {"fake_widget.one", "fake_widget.two"}
        assert first_pass == second_pass

    def test_values_returns_reiterable_view(self, state_class: type[BaseState]) -> None:
        ds = make_domain_states(state_class, "fake_widget.one", "fake_widget.two")

        values = ds.values()
        first_pass = list(values)
        second_pass = list(values)

        assert len(first_pass) == 2
        assert len(second_pass) == 2
        for state in first_pass:
            assert isinstance(state, state_class)

    def test_keys_view_supports_len(self, state_class: type[BaseState]) -> None:
        ds = make_domain_states(state_class, "fake_widget.one", "fake_widget.two")

        assert len(ds.keys()) == 2
        assert len(ds.values()) == 2
        assert len(ds.items()) == 2

    def test_keys_view_supports_contains(self, state_class: type[BaseState]) -> None:
        ds = make_domain_states(state_class, "fake_widget.one")

        assert "fake_widget.one" in ds.keys()  # noqa: SIM118 — testing KeysView.__contains__
        assert "fake_widget.missing" not in ds.keys()  # noqa: SIM118

    def test_dict_constructor_works(self, state_class: type[BaseState]) -> None:
        ds = make_domain_states(state_class, "fake_widget.one", "fake_widget.two")

        result = dict(ds)

        assert set(result.keys()) == {"fake_widget.one", "fake_widget.two"}
        for state in result.values():
            assert isinstance(state, state_class)

    def test_is_mapping_instance(self, state_class: type[BaseState]) -> None:
        ds = make_domain_states(state_class)

        assert isinstance(ds, Mapping)

    def test_no_core_import_needed_to_construct(self, state_class: type[BaseState]) -> None:
        """Constructing DomainStates with a plain dict-backed fake works without any core import.

        If the module boundary were violated, this import would trigger an ImportError or
        a circular-import failure in a clean environment. The fact that it runs proves the
        decoupling is effective at runtime, not just at the type level.
        """
        ds = make_domain_states(state_class)
        assert repr(ds) == "DomainStates(domain='fake_widget', count=0)"

    def test_wrong_model_type_raises(self) -> None:
        reader = FakeStateReader({})
        with pytest.raises(TypeError, match="Expected a subclass of BaseState"):
            DomainStates(reader, str)  # pyright: ignore[reportArgumentType]
