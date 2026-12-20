import inspect
from collections.abc import Coroutine
from typing import Any

from hassette.models.services import ServiceResponse
from hassette.models.states import TimerListState
from hassette.models.states.base import NumericStateValue
from hassette.models.states.timer_list import TimerListAttributes, TimerStatus

from .base import BaseEntity, BaseEntitySyncFacade


class TimerListEntity(BaseEntity[TimerListState, NumericStateValue]):
    @property
    def attributes(self) -> TimerListAttributes:
        return self.state.attributes

    @property
    def sync(self) -> "TimerListEntitySyncFacade":
        """Return the typed synchronous facade for this entity."""
        return self._get_or_create_sync(TimerListEntitySyncFacade)

    @inspect.markcoroutinefunction
    def create_timer(
        self,
        *,
        duration: dict[str, int],
        name: str | None = None,
    ) -> Coroutine[Any, Any, ServiceResponse]:
        """Creates a new timer on a timer list and starts it counting down.

        Args:
            duration: How long the timer should run for.
            name: Optional name for the timer.
        """
        return self.api.call_service(
            domain=self.domain,
            service="create_timer",
            target={"entity_id": self.entity_id},
            duration=duration,
            name=name,
            return_response=True,
        )

    @inspect.markcoroutinefunction
    def pause_timer(
        self,
        *,
        timer_id: str,
    ) -> Coroutine[Any, Any, None]:
        """Pauses an active timer.

        Args:
            timer_id: The id of the timer to pause.
        """
        return self.api.call_service(
            domain=self.domain,
            service="pause_timer",
            target={"entity_id": self.entity_id},
            timer_id=timer_id,
        )

    @inspect.markcoroutinefunction
    def unpause_timer(
        self,
        *,
        timer_id: str,
    ) -> Coroutine[Any, Any, None]:
        """Resumes a paused timer.

        Args:
            timer_id: The id of the timer to resume.
        """
        return self.api.call_service(
            domain=self.domain,
            service="unpause_timer",
            target={"entity_id": self.entity_id},
            timer_id=timer_id,
        )

    @inspect.markcoroutinefunction
    def cancel_timer(
        self,
        *,
        timer_id: str,
    ) -> Coroutine[Any, Any, None]:
        """Cancels a timer without finishing it.

        Args:
            timer_id: The id of the timer to cancel.
        """
        return self.api.call_service(
            domain=self.domain,
            service="cancel_timer",
            target={"entity_id": self.entity_id},
            timer_id=timer_id,
        )

    @inspect.markcoroutinefunction
    def finish_timer(
        self,
        *,
        timer_id: str,
    ) -> Coroutine[Any, Any, None]:
        """Finishes a timer early, as if its remaining time had elapsed.

        Args:
            timer_id: The id of the timer to finish.
        """
        return self.api.call_service(
            domain=self.domain,
            service="finish_timer",
            target={"entity_id": self.entity_id},
            timer_id=timer_id,
        )

    @inspect.markcoroutinefunction
    def add_time(
        self,
        *,
        duration: dict[str, int],
        timer_id: str,
    ) -> Coroutine[Any, Any, None]:
        """Adds time to a timer.

        Args:
            duration: How much time to add to the timer.
            timer_id: The id of the timer to add time to.
        """
        return self.api.call_service(
            domain=self.domain,
            service="add_time",
            target={"entity_id": self.entity_id},
            duration=duration,
            timer_id=timer_id,
        )

    @inspect.markcoroutinefunction
    def subtract_time(
        self,
        *,
        duration: dict[str, int],
        timer_id: str,
    ) -> Coroutine[Any, Any, None]:
        """Subtracts time from a timer.

        Args:
            duration: How much time to subtract from the timer.
            timer_id: The id of the timer to subtract time from.
        """
        return self.api.call_service(
            domain=self.domain,
            service="subtract_time",
            target={"entity_id": self.entity_id},
            duration=duration,
            timer_id=timer_id,
        )

    @inspect.markcoroutinefunction
    def remove_timer(
        self,
        *,
        timer_id: str,
    ) -> Coroutine[Any, Any, None]:
        """Removes a timer from a timer list.

        Args:
            timer_id: The id of the timer to remove.
        """
        return self.api.call_service(
            domain=self.domain,
            service="remove_timer",
            target={"entity_id": self.entity_id},
            timer_id=timer_id,
        )

    @inspect.markcoroutinefunction
    def get_timers(
        self,
        *,
        status: list[TimerStatus] | None = None,
    ) -> Coroutine[Any, Any, ServiceResponse]:
        """Gets the timers on a timer list.

        Args:
            status: Only return timers with the specified statuses.
        """
        return self.api.call_service(
            domain=self.domain,
            service="get_timers",
            target={"entity_id": self.entity_id},
            status=status,
            return_response=True,
        )


class TimerListEntitySyncFacade(BaseEntitySyncFacade[TimerListState, NumericStateValue]):
    """Synchronous facade for TimerListEntity service methods."""

    def create_timer(
        self,
        *,
        duration: dict[str, int],
        name: str | None = None,
    ) -> ServiceResponse | None:
        """Creates a new timer on a timer list and starts it counting down.

        Args:
            duration: How long the timer should run for.
            name: Optional name for the timer.
        """
        return self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="create_timer",
            target={"entity_id": self.entity.entity_id},
            duration=duration,
            name=name,
            return_response=True,
        )

    def pause_timer(
        self,
        *,
        timer_id: str,
    ) -> None:
        """Pauses an active timer.

        Args:
            timer_id: The id of the timer to pause.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="pause_timer",
            target={"entity_id": self.entity.entity_id},
            timer_id=timer_id,
        )

    def unpause_timer(
        self,
        *,
        timer_id: str,
    ) -> None:
        """Resumes a paused timer.

        Args:
            timer_id: The id of the timer to resume.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="unpause_timer",
            target={"entity_id": self.entity.entity_id},
            timer_id=timer_id,
        )

    def cancel_timer(
        self,
        *,
        timer_id: str,
    ) -> None:
        """Cancels a timer without finishing it.

        Args:
            timer_id: The id of the timer to cancel.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="cancel_timer",
            target={"entity_id": self.entity.entity_id},
            timer_id=timer_id,
        )

    def finish_timer(
        self,
        *,
        timer_id: str,
    ) -> None:
        """Finishes a timer early, as if its remaining time had elapsed.

        Args:
            timer_id: The id of the timer to finish.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="finish_timer",
            target={"entity_id": self.entity.entity_id},
            timer_id=timer_id,
        )

    def add_time(
        self,
        *,
        duration: dict[str, int],
        timer_id: str,
    ) -> None:
        """Adds time to a timer.

        Args:
            duration: How much time to add to the timer.
            timer_id: The id of the timer to add time to.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="add_time",
            target={"entity_id": self.entity.entity_id},
            duration=duration,
            timer_id=timer_id,
        )

    def subtract_time(
        self,
        *,
        duration: dict[str, int],
        timer_id: str,
    ) -> None:
        """Subtracts time from a timer.

        Args:
            duration: How much time to subtract from the timer.
            timer_id: The id of the timer to subtract time from.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="subtract_time",
            target={"entity_id": self.entity.entity_id},
            duration=duration,
            timer_id=timer_id,
        )

    def remove_timer(
        self,
        *,
        timer_id: str,
    ) -> None:
        """Removes a timer from a timer list.

        Args:
            timer_id: The id of the timer to remove.
        """
        self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="remove_timer",
            target={"entity_id": self.entity.entity_id},
            timer_id=timer_id,
        )

    def get_timers(
        self,
        *,
        status: list[TimerStatus] | None = None,
    ) -> ServiceResponse | None:
        """Gets the timers on a timer list.

        Args:
            status: Only return timers with the specified statuses.
        """
        return self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="get_timers",
            target={"entity_id": self.entity.entity_id},
            status=status,
            return_response=True,
        )
