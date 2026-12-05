"""Every entity wrapper's value type matches the value type of the state model it wraps.

``BaseEntity.value`` returns ``state.value`` cast to the entity's second generic argument, so a mismatch is a
type the checker reports that the runtime never returns.
"""

import inspect
from typing import Any

import pytest

from hassette.models import entities
from hassette.models.entities.base import BaseEntity, BaseEntitySyncFacade
from hassette.models.states.base import BaseState

ENTITY_CLASSES = [
    cls
    for _, cls in inspect.getmembers(entities, inspect.isclass)
    if issubclass(cls, BaseEntity | BaseEntitySyncFacade) and cls not in (BaseEntity, BaseEntitySyncFacade)
]


def generic_args(cls: type, origin: type) -> tuple[Any, ...]:
    for klass in cls.__mro__:
        meta = getattr(klass, "__pydantic_generic_metadata__", None)
        if meta and meta["origin"] is origin and meta["args"]:
            return meta["args"]
    for klass in cls.__mro__:
        for base in getattr(klass, "__orig_bases__", ()):
            if getattr(base, "__origin__", None) is origin:
                return base.__args__
    raise AssertionError(f"{cls.__name__} has no parametrized {origin.__name__} base")


@pytest.mark.parametrize("entity_cls", ENTITY_CLASSES, ids=lambda cls: cls.__name__)
def test_entity_value_type_matches_state_value_type(entity_cls: type) -> None:
    origin = BaseEntity if issubclass(entity_cls, BaseEntity) else BaseEntitySyncFacade
    state_cls, value_type = generic_args(entity_cls, origin)

    (state_value_type,) = generic_args(state_cls, BaseState)

    assert value_type == state_value_type
