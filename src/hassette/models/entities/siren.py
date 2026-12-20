import inspect
from collections.abc import Coroutine
from typing import Any

from hassette.models.states import SirenState
from hassette.models.states.base import BoolStateValue
from hassette.models.states.siren import SirenAttributes

from .base import BaseEntity, BaseEntitySyncFacade


class SirenEntity(BaseEntity[SirenState, BoolStateValue]):
    @property
    def attributes(self) -> SirenAttributes:
        return self.state.attributes

    @property
    def sync(self) -> "SirenEntitySyncFacade":
        """Return the typed synchronous facade for this entity."""
        return self._get_or_create_sync(SirenEntitySyncFacade)

    @inspect.markcoroutinefunction
    def turn_on(
        self,
        *,
        duration: str | None = None,
        tone: str | None = None,
        volume_level: float | None = None,
    ) -> Coroutine[Any, Any, None]:
        """Turns on a siren.

        Args:
            duration: Number of seconds the sound is played. Must be supported by the integration.
            tone: The tone to emit. When `available_tones` property is a map, either the key or the value can be used.
                Must be supported by the integration.
            volume_level: The volume. 0 is inaudible, 1 is the maximum volume. Must be supported by the integration.
        """
        return self.api.call_service(
            domain=self.domain,
            service="turn_on",
            target={"entity_id": self.entity_id},
            duration=duration,
            tone=tone,
            volume_level=volume_level,
        )

    @inspect.markcoroutinefunction
    def turn_off(self) -> Coroutine[Any, Any, None]:
        """Turns off a siren."""
        return self.api.call_service(
            domain=self.domain,
            service="turn_off",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def toggle(self) -> Coroutine[Any, Any, None]:
        """Toggles a siren on/off."""
        return self.api.call_service(
            domain=self.domain,
            service="toggle",
            target={"entity_id": self.entity_id},
        )


class SirenEntitySyncFacade(BaseEntitySyncFacade[SirenState, BoolStateValue]):
    """Synchronous facade for SirenEntity service methods."""

    def turn_on(
        self,
        *,
        duration: str | None = None,
        tone: str | None = None,
        volume_level: float | None = None,
    ) -> None:
        """Turns on a siren.

        Args:
            duration: Number of seconds the sound is played. Must be supported by the integration.
            tone: The tone to emit. When `available_tones` property is a map, either the key or the value can be used.
                Must be supported by the integration.
            volume_level: The volume. 0 is inaudible, 1 is the maximum volume. Must be supported by the integration.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="turn_on",
            target={"entity_id": self.entity.entity_id},
            duration=duration,
            tone=tone,
            volume_level=volume_level,
        )

    def turn_off(self) -> None:
        """Turns off a siren."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="turn_off",
            target={"entity_id": self.entity.entity_id},
        )

    def toggle(self) -> None:
        """Toggles a siren on/off."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="toggle",
            target={"entity_id": self.entity.entity_id},
        )
