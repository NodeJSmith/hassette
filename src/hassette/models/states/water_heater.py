from enum import IntFlag, StrEnum
from typing import Literal

from pydantic import AliasChoices, Field

from .base import AttributesBase, StringBaseState


class WaterHeaterEntityCapabilityAttribute(StrEnum):
    MIN_TEMP = "min_temp"
    MAX_TEMP = "max_temp"
    TARGET_TEMP_STEP = "target_temp_step"
    OPERATION_LIST = "operation_list"
    TEMPERATURE_UNIT = "temperature_unit"


class WaterHeaterEntityStateAttribute(StrEnum):
    CURRENT_TEMPERATURE = "current_temperature"
    TARGET_TEMPERATURE = "temperature"
    TEMPERATURE = "temperature"
    TARGET_TEMP_HIGH = "target_temp_high"
    TARGET_TEMP_LOW = "target_temp_low"
    OPERATION_MODE = "operation_mode"
    AWAY_MODE = "away_mode"
    TEMPERATURE_UNIT = "temperature_unit"


class WaterHeaterService(StrEnum):
    SET_AWAY_MODE = "set_away_mode"
    SET_OPERATION_MODE = "set_operation_mode"
    SET_TEMPERATURE = "set_temperature"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"


class WaterHeaterServiceArgument(StrEnum):
    AWAY_MODE = "away_mode"
    OPERATION_MODE = "operation_mode"
    TEMPERATURE = "temperature"


class WaterHeaterEntityFeature(IntFlag):
    TARGET_TEMPERATURE = 1
    OPERATION_MODE = 2
    AWAY_MODE = 4
    ON_OFF = 8


class WaterHeaterAttributes(AttributesBase):
    current_operation: str | None = Field(default=None)
    is_away_mode_on: bool | None = Field(default=None)
    max_temp: float | None = Field(default=None)
    min_temp: float | None = Field(default=None)
    current_temperature: float | None = Field(default=None)
    target_temperature_high: float | None = Field(
        default=None, validation_alias=AliasChoices("target_temp_high", "target_temperature_high")
    )
    target_temperature_low: float | None = Field(
        default=None, validation_alias=AliasChoices("target_temp_low", "target_temperature_low")
    )
    target_temperature: float | None = Field(
        default=None, validation_alias=AliasChoices("temperature", "target_temperature")
    )
    temperature_unit: str | None = Field(default=None)
    operation_list: list[str] | None = Field(default=None)
    precision: float | None = Field(default=None)
    target_temperature_step: float | None = Field(
        default=None, validation_alias=AliasChoices("target_temp_step", "target_temperature_step")
    )

    @property
    def supports_target_temperature(self) -> bool:
        return self.has_feature(WaterHeaterEntityFeature.TARGET_TEMPERATURE)

    @property
    def supports_operation_mode(self) -> bool:
        return self.has_feature(WaterHeaterEntityFeature.OPERATION_MODE)

    @property
    def supports_away_mode(self) -> bool:
        return self.has_feature(WaterHeaterEntityFeature.AWAY_MODE)

    @property
    def supports_on_off(self) -> bool:
        return self.has_feature(WaterHeaterEntityFeature.ON_OFF)


class WaterHeaterState(StringBaseState):
    """Representation of a Home Assistant water_heater state.

    See: https://www.home-assistant.io/integrations/water_heater/
    """

    domain: Literal["water_heater"]

    attributes: WaterHeaterAttributes
