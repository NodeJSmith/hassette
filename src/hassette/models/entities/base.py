import typing
from typing import Any, Generic, Self, cast

from pydantic import BaseModel, ConfigDict, PrivateAttr

from hassette import context
from hassette.types import StateT, StateValueT

if typing.TYPE_CHECKING:
    from hassette import Api, Hassette


EntityT = typing.TypeVar("EntityT", bound="BaseEntity", covariant=True)
"""Represents a specific entity type, e.g., LightEntity, SensorEntity, etc."""


class BaseEntity(BaseModel, Generic[StateT, StateValueT]):  # noqa: UP046 - declared covariant; writable fields would make PEP 695 infer invariance
    """Base class for all entities."""

    model_config = ConfigDict(extra="allow", arbitrary_types_allowed=True)

    state: StateT
    _api: "Api | None" = PrivateAttr(default=None, init=False)
    """The ``Api`` that fetched this entity (set by ``Api.get_entity``), so its actions are that app's writes."""

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Self:
        """Copy the entity and its state, sharing the ``Api`` it was fetched by, which can't be copied."""
        memo = {} if memo is None else memo
        if self._api is not None:
            memo[id(self._api)] = self._api
        return super().__deepcopy__(memo)

    async def refresh(self) -> StateT:
        """Re-fetch this entity's state from Home Assistant and replace ``state`` with it.

        The fetch goes through ``api`` (see that property).

        Returns:
            The newly fetched state.

        Raises:
            RuntimeError: if the entity has no bound ``Api`` and no Hassette instance is active in the current context.
            ValidationError: if the fetched data doesn't fit the entity's ``state`` type. ``state`` is left unchanged.
        """
        raw = await self.api.get_state_raw(self.entity_id)
        # Validate ``raw`` as the declared ``state`` field only: ``model_validate({"state": raw})`` would fail for a
        # subclass with other required fields. Pydantic sets the field before it runs a model's "after" validators, so
        # this works on a copy, and one that raises leaves this entity's ``state`` alone.
        updated = self.model_copy()
        type(self).__pydantic_validator__.validate_assignment(updated, "state", raw)
        self.state = updated.state
        return self.state

    @property
    def value(self) -> StateValueT:
        """The value of the entity's current state, typed as ``StateValueT``."""
        return cast("StateValueT", self.state.value)

    @property
    def entity_id(self) -> str:
        """The entity's ID (e.g. ``light.kitchen``), read from ``state``."""
        return self.state.entity_id

    @property
    def domain(self) -> str:
        """The entity's domain (e.g. ``light``), read from ``state``."""
        return self.state.domain

    @property
    def hassette(self) -> "Hassette":
        """Get the Hassette instance for this entity.

        Resolved at call time from the current root (``hassette.context``), not stored on the entity.
        An entity used when no root is current raises ``HassetteNotInitializedError``.
        """
        return context.get_hassette()

    @property
    def api(self) -> "Api":
        """The ``Api`` this entity's actions go through.

        The app's own ``Api`` when the app fetched the entity with ``get_entity``, so the actions are recorded
        as that app's writes. Otherwise the framework's, resolved at call time (see the ``hassette`` property).
        """
        if self._api is not None:
            return self._api
        return self.hassette.api

    @property
    def sync(self) -> "BaseEntitySyncFacade[StateT, StateValueT]":
        """Return the typed synchronous facade for this entity."""
        return BaseEntitySyncFacade(entity=self)


class BaseEntitySyncFacade(Generic[StateT, StateValueT]):  # noqa: UP046 - declared covariant; writable fields would make PEP 695 infer invariance
    """Base for the synchronous facades returned by an entity's ``sync`` property.

    Holds the wrapped ``entity``. Domain facades (e.g. ``LightEntitySyncFacade``) extend it with
    synchronous wrappers for their entity's actions.
    """

    entity: BaseEntity[StateT, StateValueT]

    def __init__(self, entity: BaseEntity[StateT, StateValueT]) -> None:
        self.entity = entity
