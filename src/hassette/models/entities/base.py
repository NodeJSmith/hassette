import typing
from typing import Any, Generic, cast

from pydantic import BaseModel, ConfigDict, PrivateAttr

from hassette import context
from hassette.types import StateT, StateValueT

if typing.TYPE_CHECKING:
    from hassette import Api, Hassette


EntityT = typing.TypeVar("EntityT", bound="BaseEntity", covariant=True)
"""Represents a specific entity type, e.g., LightEntity, SensorEntity, etc."""

# Internal (underscore -> excluded from the generated entities __all__): the facade type a
# domain entity's .sync property creates and caches via _get_or_create_sync.
_FacadeT = typing.TypeVar("_FacadeT", bound="BaseEntitySyncFacade[Any, Any]")


class BaseEntity(BaseModel, Generic[StateT, StateValueT]):
    """Base class for all entities."""

    model_config = ConfigDict(extra="allow", arbitrary_types_allowed=True)

    state: StateT
    _sync: "BaseEntitySyncFacade[StateT, StateValueT] | None" = PrivateAttr(default=None, init=False)
    _api: "Api | None" = PrivateAttr(default=None, init=False)
    """The ``Api`` that fetched this entity (set by ``Api.get_entity``), so its actions are that app's writes."""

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

    def _get_or_create_sync(self, facade_cls: type[_FacadeT]) -> _FacadeT:
        """Return the cached sync facade, creating it from ``facade_cls`` on first access.

        Single caching authority for ``.sync`` — domain entities override only the facade
        type via their ``sync`` property, not this caching logic. A subclass that doesn't
        override ``sync`` inherits its parent's and gets the parent's facade.

        Raises:
            TypeError: if one entity instance is asked for a ``facade_cls`` that disagrees with
                the facade already cached on it, rather than hand back a wrongly-typed facade.
        """
        if self._sync is None:
            self._sync = facade_cls(entity=self)
        if not isinstance(self._sync, facade_cls):
            raise TypeError(f"Cached sync facade is {type(self._sync).__name__}, expected {facade_cls.__name__}")
        return self._sync

    @property
    def sync(self) -> "BaseEntitySyncFacade[StateT, StateValueT]":
        """Return the typed synchronous facade for this entity."""
        return self._get_or_create_sync(BaseEntitySyncFacade)


class BaseEntitySyncFacade(Generic[StateT, StateValueT]):
    """Base for the synchronous facades returned by an entity's ``sync`` property.

    Holds the wrapped ``entity``. Domain facades (e.g. ``LightEntitySyncFacade``) extend it with
    synchronous wrappers for their entity's actions.
    """

    entity: BaseEntity[StateT, StateValueT]

    def __init__(self, entity: BaseEntity[StateT, StateValueT]) -> None:
        self.entity = entity
