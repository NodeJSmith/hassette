import inspect
from collections.abc import Coroutine
from typing import Any

from hassette.models.states import LawnMowerState
from hassette.models.states.base import StringStateValue
from hassette.models.states.lawn_mower import LawnMowerAttributes

from .base import BaseEntity, BaseEntitySyncFacade


class LawnMowerEntity(BaseEntity[LawnMowerState, StringStateValue]):
    @property
    def attributes(self) -> LawnMowerAttributes:
        return self.state.attributes

    @property
    def sync(self) -> "LawnMowerEntitySyncFacade":
        """Return the typed synchronous facade for this entity."""
        return self._get_or_create_sync(LawnMowerEntitySyncFacade)

    @inspect.markcoroutinefunction
    def start_mowing(self) -> Coroutine[Any, Any, None]:
        """Starts a lawn mower's mowing task."""
        return self.api.call_service(
            domain=self.domain,
            service="start_mowing",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def dock(self) -> Coroutine[Any, Any, None]:
        """Returns a lawn mower to its dock."""
        return self.api.call_service(
            domain=self.domain,
            service="dock",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def pause(self) -> Coroutine[Any, Any, None]:
        """Pauses a lawn mower's current task."""
        return self.api.call_service(
            domain=self.domain,
            service="pause",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def stop(self) -> Coroutine[Any, Any, None]:
        """Stops a lawn mower's current task."""
        return self.api.call_service(
            domain=self.domain,
            service="stop",
            target={"entity_id": self.entity_id},
        )


class LawnMowerEntitySyncFacade(BaseEntitySyncFacade[LawnMowerState, StringStateValue]):
    """Synchronous facade for LawnMowerEntity service methods."""

    def start_mowing(self) -> None:
        """Starts a lawn mower's mowing task."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="start_mowing",
            target={"entity_id": self.entity.entity_id},
        )

    def dock(self) -> None:
        """Returns a lawn mower to its dock."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="dock",
            target={"entity_id": self.entity.entity_id},
        )

    def pause(self) -> None:
        """Pauses a lawn mower's current task."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="pause",
            target={"entity_id": self.entity.entity_id},
        )

    def stop(self) -> None:
        """Stops a lawn mower's current task."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="stop",
            target={"entity_id": self.entity.entity_id},
        )
