"""The entity states a test harness holds in place of Home Assistant's state machine."""

import copy
import json
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, NamedTuple

from hassette.const import NOT_PROVIDED
from hassette.events import HassPayload
from hassette.events.hass.hass import RawStateChangePayload
from hassette.exceptions import EntityNotFoundError
from hassette.testing._factories import make_state_dict, new_context
from hassette.utils.hass_utils import valid_entity_id
from hassette.utils.request_utils import json_dump

if TYPE_CHECKING:
    from hassette.events import AnyEvent, HassStateDict


class StateChange(NamedTuple):
    """The two states of a ``state_changed`` event."""

    old_state: "HassStateDict | None"
    """The entity's state before the change; None if it didn't exist."""
    new_state: "HassStateDict | None"
    """The entity's state after the change; None if it was removed."""


class FakeStates:
    """What Home Assistant knows about each entity, as raw state dicts, separate from the app's own state cache.

    One per harness root (``HarnessHassette.fake_states``), read by everything there that stands in for Home
    Assistant. Seeding writes it, and so does every ``state_changed`` event the root sends (``apply_event``). So an
    app's write is two steps: ``change_for_write`` or ``change_for_delete`` only says which event Home Assistant would
    send, and sending that event stores the result. States are copied in and out, so nothing a caller holds is shared
    with the store.
    """

    def __init__(self) -> None:
        self._states: dict[str, HassStateDict] = {}

    def get(self, entity_id: str) -> "HassStateDict | None":
        """Return an entity's state, or None if it doesn't exist."""
        return copy.deepcopy(self._states.get(entity_id))

    def all(self) -> "list[HassStateDict]":
        """Return every entity's state."""
        return copy.deepcopy(list(self._states.values()))

    def store(self, records: "Iterable[HassStateDict]") -> None:
        """Store complete states, replacing any the entities already had."""
        self._states.update({record["entity_id"]: copy.deepcopy(record) for record in records})

    def clear(self) -> None:
        """Forget every entity."""
        self._states.clear()

    def apply_event(self, event: "AnyEvent") -> None:
        """Store what a ``state_changed`` event says: its new state, or the entity's removal. Ignores other events."""
        payload = event.payload
        if not isinstance(payload, HassPayload) or not isinstance(payload.data, RawStateChangePayload):
            return
        entity_id, new_state = payload.data.entity_id, payload.data.new_state
        if new_state is None:
            self._states.pop(entity_id, None)
        else:
            self._states[entity_id] = copy.deepcopy(new_state)

    def change_for_write(
        self, entity_id: str, state: str, attributes: dict[str, Any], stamp: str
    ) -> StateChange | None:
        """Work out the change Home Assistant would announce for a state write, without storing it.

        Returns None if nothing would change.
        """
        old_state = self.get(entity_id)
        new_state = next_state(entity_id, old_state, state, attributes, stamp)
        return None if is_same_state(old_state, new_state) else StateChange(old_state, new_state)

    def change_for_delete(self, entity_id: str) -> StateChange:
        """Work out the change Home Assistant would announce for removing an entity, without storing it.

        Raises:
            EntityNotFoundError: If the entity doesn't exist.
        """
        return StateChange(self.require(entity_id), None)

    def require(self, entity_id: str) -> "HassStateDict":
        """Return an entity's state.

        Raises:
            EntityNotFoundError: If the entity doesn't exist.
        """
        state = self.get(entity_id)
        if state is None:
            raise EntityNotFoundError(
                f"Entity {entity_id!r} not found. If the app should find it, seed it with AppTestHarness.set_state() "
                "or HassetteHarness.seed_state()."
            )
        return state


def next_state(
    entity_id: str, old_state: "HassStateDict | None", state: str, attributes: dict[str, Any], stamp: str
) -> "HassStateDict":
    """Build the state that follows ``old_state``, stamped ``stamp``.

    ``last_changed`` moves only when the state value does: a change to the attributes alone keeps it.
    """
    last_changed: str | None = stamp
    if old_state is not None and old_state["state"] == state:
        last_changed = old_state.get("last_changed")
    return make_state_dict(entity_id, state, attributes, last_changed, stamp)


def previous_state(
    entity_id: str, stored: "HassStateDict | None", old_value: Any, old_attrs: dict[str, Any] | None, stamp: str
) -> "HassStateDict | None":
    """The old state of a simulated change: ``stored``, with whatever the test passed in place of its own.

    An ``old_value`` of None means the entity didn't exist, whatever is stored, and leaves ``old_attrs`` unused. Any
    other ``old_value`` that isn't the stored one is a made-up state, stamped ``stamp``.

    Raises:
        ValueError: If ``old_value`` was omitted and there is no stored state.
    """
    if old_value is None:
        return None
    if old_value is NOT_PROVIDED and stored is None:
        raise ValueError(
            f"{entity_id!r} doesn't exist, so its old state is unknown. Seed it with set_state({entity_id!r}, ...) "
            "first, or pass old_value=None if this change creates it."
        )
    if stored is not None and (old_value is NOT_PROVIDED or stored["state"] == str(old_value)):
        return stored if old_attrs is None else {**stored, "attributes": old_attrs}
    if old_attrs is None:
        old_attrs = {} if stored is None else stored["attributes"]
    return make_state_dict(entity_id, str(old_value), old_attrs, stamp, stamp)


def is_same_state(old_state: "HassStateDict | None", new_state: "HassStateDict | None") -> bool:
    """Whether Home Assistant would see no change between two states: the same value and the same attributes."""
    if old_state is None or new_state is None:
        return old_state is new_state
    return old_state["state"] == new_state["state"] and is_same_value(old_state["attributes"], new_state["attributes"])


def is_same_value(old: object, new: object) -> bool:
    """Whether two attribute values, or sets of them, are the same once sent as JSON.

    Home Assistant only ever holds what JSON carries, while a seed can hold a tuple where a write sends a list.
    """
    return old == new or json.loads(json_dump(old)) == json.loads(json_dump(new))


def complete_seeds(records: "Iterable[HassStateDict]", stamp: str) -> "list[HassStateDict]":
    """Check a batch of states a test seeds, and return copies with everything Home Assistant would have filled in.

    A state that isn't text is converted with ``str()``. A missing ``last_changed`` or ``last_updated`` becomes
    ``stamp``, and a missing context a new one.

    Raises:
        ValueError: If a record isn't a state dict with a valid entity id, a state and attributes, or if two
            records name the same entity. The message names the bad one.
    """
    completed: dict[str, HassStateDict] = {}
    for record in records:
        if not isinstance(record, Mapping):
            raise ValueError(
                f"Can't seed {record!r}: each state must be a dict like the ones make_state_dict() builds, "
                "e.g. set_states([make_state_dict('light.kitchen', 'on')])."
            )
        entity_id = record.get("entity_id")
        if not isinstance(entity_id, str) or not valid_entity_id(entity_id):
            raise ValueError(f"Can't seed {entity_id!r}: it isn't a valid entity id, such as 'light.kitchen'.")
        if entity_id in completed:
            raise ValueError(f"Can't seed {entity_id!r} twice in one call.")
        if record.get("state") is None:
            raise ValueError(
                f"Can't seed {entity_id!r} without a state. For an entity that doesn't exist, seed nothing."
            )
        if not isinstance(record.get("attributes"), Mapping):
            raise ValueError(
                f"Can't seed {entity_id!r}: its attributes must be a dict, not {record.get('attributes')!r}."
            )
        seed = copy.deepcopy(record)
        seed["state"] = str(seed["state"])
        seed["last_changed"] = seed.get("last_changed") or stamp
        seed["last_updated"] = seed.get("last_updated") or stamp
        seed["context"] = seed.get("context") or new_context()
        completed[entity_id] = seed
    return list(completed.values())
