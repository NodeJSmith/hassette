import inspect
from collections.abc import Coroutine
from typing import Any, Literal

from hassette.models.services import ServiceResponse
from hassette.models.states import WeatherState
from hassette.models.states.base import StringStateValue
from hassette.models.states.weather import WeatherAttributes

from .base import BaseEntity, BaseEntitySyncFacade

WeatherType = Literal["daily", "hourly", "twice_daily"]


class WeatherEntity(BaseEntity[WeatherState, StringStateValue]):
    @property
    def attributes(self) -> WeatherAttributes:
        return self.state.attributes

    @property
    def sync(self) -> "WeatherEntitySyncFacade":
        """Return the typed synchronous facade for this entity."""
        return self._get_or_create_sync(WeatherEntitySyncFacade)

    @inspect.markcoroutinefunction
    def get_forecasts(
        self,
        *,
        type: WeatherType,
    ) -> Coroutine[Any, Any, ServiceResponse]:
        """Retrieves the forecasts from one or more weather services.

        Args:
            type: The scope of the weather forecast.
        """
        return self.api.call_service(
            domain=self.domain,
            service="get_forecasts",
            target={"entity_id": self.entity_id},
            type=type,
            return_response=True,
        )


class WeatherEntitySyncFacade(BaseEntitySyncFacade[WeatherState, StringStateValue]):
    """Synchronous facade for WeatherEntity service methods."""

    def get_forecasts(
        self,
        *,
        type: WeatherType,
    ) -> ServiceResponse | None:
        """Retrieves the forecasts from one or more weather services.

        Args:
            type: The scope of the weather forecast.
        """
        return self.entity.api.sync.call_service(
            domain=self.entity.domain,
            service="get_forecasts",
            target={"entity_id": self.entity.entity_id},
            type=type,
            return_response=True,
        )
