import inspect
from collections.abc import Coroutine
from typing import Any

from hassette.models.states import CoverState
from hassette.models.states.base import StringStateValue
from hassette.models.states.cover import CoverAttributes

from .base import BaseEntity, BaseEntitySyncFacade


class CoverEntity(BaseEntity[CoverState, StringStateValue]):
    @property
    def attributes(self) -> CoverAttributes:
        return self.state.attributes

    @property
    def sync(self) -> "CoverEntitySyncFacade":
        """Return the typed synchronous facade for this entity."""
        return self._get_or_create_sync(CoverEntitySyncFacade)

    @inspect.markcoroutinefunction
    def open_cover(
        self,
        *,
        speed: str | None = None,
    ) -> Coroutine[Any, Any, None]:
        """Opens a cover.

        Args:
            speed: Speed at which to open the cover.
        """
        return self.api.call_service(
            domain=self.domain,
            service="open_cover",
            target={"entity_id": self.entity_id},
            speed=speed,
        )

    @inspect.markcoroutinefunction
    def close_cover(
        self,
        *,
        speed: str | None = None,
    ) -> Coroutine[Any, Any, None]:
        """Closes a cover.

        Args:
            speed: Speed at which to close the cover.
        """
        return self.api.call_service(
            domain=self.domain,
            service="close_cover",
            target={"entity_id": self.entity_id},
            speed=speed,
        )

    @inspect.markcoroutinefunction
    def toggle(self) -> Coroutine[Any, Any, None]:
        """Toggles a cover open/closed."""
        return self.api.call_service(
            domain=self.domain,
            service="toggle",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def set_cover_position(
        self,
        *,
        position: int | float,
        speed: str | None = None,
    ) -> Coroutine[Any, Any, None]:
        """Moves a cover to a specific position.

        Args:
            position: Target position.
            speed: Speed at which to move the cover.
        """
        return self.api.call_service(
            domain=self.domain,
            service="set_cover_position",
            target={"entity_id": self.entity_id},
            position=position,
            speed=speed,
        )

    @inspect.markcoroutinefunction
    def stop_cover(self) -> Coroutine[Any, Any, None]:
        """Stops a cover's movement."""
        return self.api.call_service(
            domain=self.domain,
            service="stop_cover",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def open_cover_tilt(self) -> Coroutine[Any, Any, None]:
        """Tilts a cover open."""
        return self.api.call_service(
            domain=self.domain,
            service="open_cover_tilt",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def close_cover_tilt(self) -> Coroutine[Any, Any, None]:
        """Tilts a cover to close."""
        return self.api.call_service(
            domain=self.domain,
            service="close_cover_tilt",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def toggle_cover_tilt(self) -> Coroutine[Any, Any, None]:
        """Toggles a cover tilt open/closed."""
        return self.api.call_service(
            domain=self.domain,
            service="toggle_cover_tilt",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def set_cover_tilt_position(
        self,
        *,
        tilt_position: int | float,
    ) -> Coroutine[Any, Any, None]:
        """Moves a cover tilt to a specific position.

        Args:
            tilt_position: Target tilt positition.
        """
        return self.api.call_service(
            domain=self.domain,
            service="set_cover_tilt_position",
            target={"entity_id": self.entity_id},
            tilt_position=tilt_position,
        )

    @inspect.markcoroutinefunction
    def stop_cover_tilt(self) -> Coroutine[Any, Any, None]:
        """Stops a tilting cover movement."""
        return self.api.call_service(
            domain=self.domain,
            service="stop_cover_tilt",
            target={"entity_id": self.entity_id},
        )


class CoverEntitySyncFacade(BaseEntitySyncFacade[CoverState, StringStateValue]):
    """Synchronous facade for CoverEntity service methods."""

    def open_cover(
        self,
        *,
        speed: str | None = None,
    ) -> None:
        """Opens a cover.

        Args:
            speed: Speed at which to open the cover.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="open_cover",
            target={"entity_id": self.entity.entity_id},
            speed=speed,
        )

    def close_cover(
        self,
        *,
        speed: str | None = None,
    ) -> None:
        """Closes a cover.

        Args:
            speed: Speed at which to close the cover.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="close_cover",
            target={"entity_id": self.entity.entity_id},
            speed=speed,
        )

    def toggle(self) -> None:
        """Toggles a cover open/closed."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="toggle",
            target={"entity_id": self.entity.entity_id},
        )

    def set_cover_position(
        self,
        *,
        position: int | float,
        speed: str | None = None,
    ) -> None:
        """Moves a cover to a specific position.

        Args:
            position: Target position.
            speed: Speed at which to move the cover.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="set_cover_position",
            target={"entity_id": self.entity.entity_id},
            position=position,
            speed=speed,
        )

    def stop_cover(self) -> None:
        """Stops a cover's movement."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="stop_cover",
            target={"entity_id": self.entity.entity_id},
        )

    def open_cover_tilt(self) -> None:
        """Tilts a cover open."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="open_cover_tilt",
            target={"entity_id": self.entity.entity_id},
        )

    def close_cover_tilt(self) -> None:
        """Tilts a cover to close."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="close_cover_tilt",
            target={"entity_id": self.entity.entity_id},
        )

    def toggle_cover_tilt(self) -> None:
        """Toggles a cover tilt open/closed."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="toggle_cover_tilt",
            target={"entity_id": self.entity.entity_id},
        )

    def set_cover_tilt_position(
        self,
        *,
        tilt_position: int | float,
    ) -> None:
        """Moves a cover tilt to a specific position.

        Args:
            tilt_position: Target tilt positition.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="set_cover_tilt_position",
            target={"entity_id": self.entity.entity_id},
            tilt_position=tilt_position,
        )

    def stop_cover_tilt(self) -> None:
        """Stops a tilting cover movement."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="stop_cover_tilt",
            target={"entity_id": self.entity.entity_id},
        )
