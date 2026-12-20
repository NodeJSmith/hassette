import inspect
from collections.abc import Coroutine
from typing import Any

from hassette.models.states import VacuumState
from hassette.models.states.base import StringStateValue
from hassette.models.states.vacuum import VacuumAttributes

from .base import BaseEntity, BaseEntitySyncFacade


class VacuumEntity(BaseEntity[VacuumState, StringStateValue]):
    @property
    def attributes(self) -> VacuumAttributes:
        return self.state.attributes

    @property
    def sync(self) -> "VacuumEntitySyncFacade":
        """Return the typed synchronous facade for this entity."""
        return self._get_or_create_sync(VacuumEntitySyncFacade)

    @inspect.markcoroutinefunction
    def stop(self) -> Coroutine[Any, Any, None]:
        """Stops a vacuum cleaner's current task."""
        return self.api.call_service(
            domain=self.domain,
            service="stop",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def locate(self) -> Coroutine[Any, Any, None]:
        """Locates a vacuum cleaner."""
        return self.api.call_service(
            domain=self.domain,
            service="locate",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def start(self) -> Coroutine[Any, Any, None]:
        """Starts or resumes a vacuum cleaner's cleaning task."""
        return self.api.call_service(
            domain=self.domain,
            service="start",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def pause(self) -> Coroutine[Any, Any, None]:
        """Pauses a vacuum cleaner's current task."""
        return self.api.call_service(
            domain=self.domain,
            service="pause",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def return_to_base(self) -> Coroutine[Any, Any, None]:
        """Sends a vacuum cleaner back to its dock."""
        return self.api.call_service(
            domain=self.domain,
            service="return_to_base",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def clean_spot(self) -> Coroutine[Any, Any, None]:
        """Tells a vacuum cleaner to do a spot clean-up."""
        return self.api.call_service(
            domain=self.domain,
            service="clean_spot",
            target={"entity_id": self.entity_id},
        )

    @inspect.markcoroutinefunction
    def clean_area(
        self,
        *,
        cleaning_area_id: list[str],
    ) -> Coroutine[Any, Any, None]:
        """Tells a vacuum cleaner to clean one or more areas.

        Args:
            cleaning_area_id: Areas to clean.
        """
        return self.api.call_service(
            domain=self.domain,
            service="clean_area",
            target={"entity_id": self.entity_id},
            cleaning_area_id=cleaning_area_id,
        )

    @inspect.markcoroutinefunction
    def send_command(
        self,
        *,
        command: str,
        params: Any | None = None,
    ) -> Coroutine[Any, Any, None]:
        """Sends a command to a vacuum cleaner.

        Args:
            command: Command to execute. The commands are integration-specific.
            params: Parameters for the command. The parameters are integration-specific.
        """
        return self.api.call_service(
            domain=self.domain,
            service="send_command",
            target={"entity_id": self.entity_id},
            command=command,
            params=params,
        )

    @inspect.markcoroutinefunction
    def set_fan_speed(
        self,
        *,
        fan_speed: str,
    ) -> Coroutine[Any, Any, None]:
        """Sets the fan speed of a vacuum cleaner.

        Args:
            fan_speed: Fan speed. The value depends on the integration. Some integrations have speed steps, like
                'medium'. Some use a percentage, between 0 and 100.
        """
        return self.api.call_service(
            domain=self.domain,
            service="set_fan_speed",
            target={"entity_id": self.entity_id},
            fan_speed=fan_speed,
        )


class VacuumEntitySyncFacade(BaseEntitySyncFacade[VacuumState, StringStateValue]):
    """Synchronous facade for VacuumEntity service methods."""

    def stop(self) -> None:
        """Stops a vacuum cleaner's current task."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="stop",
            target={"entity_id": self.entity.entity_id},
        )

    def locate(self) -> None:
        """Locates a vacuum cleaner."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="locate",
            target={"entity_id": self.entity.entity_id},
        )

    def start(self) -> None:
        """Starts or resumes a vacuum cleaner's cleaning task."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="start",
            target={"entity_id": self.entity.entity_id},
        )

    def pause(self) -> None:
        """Pauses a vacuum cleaner's current task."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="pause",
            target={"entity_id": self.entity.entity_id},
        )

    def return_to_base(self) -> None:
        """Sends a vacuum cleaner back to its dock."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="return_to_base",
            target={"entity_id": self.entity.entity_id},
        )

    def clean_spot(self) -> None:
        """Tells a vacuum cleaner to do a spot clean-up."""
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="clean_spot",
            target={"entity_id": self.entity.entity_id},
        )

    def clean_area(
        self,
        *,
        cleaning_area_id: list[str],
    ) -> None:
        """Tells a vacuum cleaner to clean one or more areas.

        Args:
            cleaning_area_id: Areas to clean.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="clean_area",
            target={"entity_id": self.entity.entity_id},
            cleaning_area_id=cleaning_area_id,
        )

    def send_command(
        self,
        *,
        command: str,
        params: Any | None = None,
    ) -> None:
        """Sends a command to a vacuum cleaner.

        Args:
            command: Command to execute. The commands are integration-specific.
            params: Parameters for the command. The parameters are integration-specific.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="send_command",
            target={"entity_id": self.entity.entity_id},
            command=command,
            params=params,
        )

    def set_fan_speed(
        self,
        *,
        fan_speed: str,
    ) -> None:
        """Sets the fan speed of a vacuum cleaner.

        Args:
            fan_speed: Fan speed. The value depends on the integration. Some integrations have speed steps, like
                'medium'. Some use a percentage, between 0 and 100.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="set_fan_speed",
            target={"entity_id": self.entity.entity_id},
            fan_speed=fan_speed,
        )
