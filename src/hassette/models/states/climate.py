from enum import IntFlag, StrEnum
from typing import Literal

from pydantic import AliasChoices, Field

from .base import AttributesBase, StringBaseState


class HVACMode(StrEnum):
    OFF = "off"
    HEAT = "heat"
    COOL = "cool"
    HEAT_COOL = "heat_cool"
    AUTO = "auto"
    DRY = "dry"
    FAN_ONLY = "fan_only"


class HVACAction(StrEnum):
    COOLING = "cooling"
    DEFROSTING = "defrosting"
    DRYING = "drying"
    FAN = "fan"
    HEATING = "heating"
    IDLE = "idle"
    OFF = "off"
    PREHEATING = "preheating"


class ClimateEntityCapabilityAttribute(StrEnum):
    HVAC_MODES = "hvac_modes"
    MIN_TEMP = "min_temp"
    MAX_TEMP = "max_temp"
    TARGET_TEMP_STEP = "target_temp_step"
    MIN_HUMIDITY = "min_humidity"
    MAX_HUMIDITY = "max_humidity"
    TARGET_HUMIDITY_STEP = "target_humidity_step"
    FAN_MODES = "fan_modes"
    PRESET_MODES = "preset_modes"
    SWING_MODES = "swing_modes"
    SWING_HORIZONTAL_MODES = "swing_horizontal_modes"
    TEMPERATURE_UNIT = "temperature_unit"


class ClimateEntityStateAttribute(StrEnum):
    CURRENT_TEMPERATURE = "current_temperature"
    TARGET_TEMPERATURE = "temperature"
    TEMPERATURE = "temperature"
    TARGET_TEMP_HIGH = "target_temp_high"
    TARGET_TEMP_LOW = "target_temp_low"
    CURRENT_HUMIDITY = "current_humidity"
    TARGET_HUMIDITY = "humidity"
    HUMIDITY = "humidity"
    FAN_MODE = "fan_mode"
    HVAC_ACTION = "hvac_action"
    PRESET_MODE = "preset_mode"
    SWING_MODE = "swing_mode"
    SWING_HORIZONTAL_MODE = "swing_horizontal_mode"
    TEMPERATURE_UNIT = "temperature_unit"


class ClimateService(StrEnum):
    SET_FAN_MODE = "set_fan_mode"
    SET_HUMIDITY = "set_humidity"
    SET_HVAC_MODE = "set_hvac_mode"
    SET_PRESET_MODE = "set_preset_mode"
    SET_SWING_HORIZONTAL_MODE = "set_swing_horizontal_mode"
    SET_SWING_MODE = "set_swing_mode"
    SET_TEMPERATURE = "set_temperature"
    TOGGLE = "toggle"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"


class ClimateServiceArgument(StrEnum):
    FAN_MODE = "fan_mode"
    HUMIDITY = "humidity"
    HVAC_MODE = "hvac_mode"
    PRESET_MODE = "preset_mode"
    SWING_HORIZONTAL_MODE = "swing_horizontal_mode"
    SWING_MODE = "swing_mode"
    TARGET_TEMP_HIGH = "target_temp_high"
    TARGET_TEMP_LOW = "target_temp_low"
    TEMPERATURE = "temperature"


class ClimateEntityFeature(IntFlag):
    TARGET_TEMPERATURE = 1
    TARGET_TEMPERATURE_RANGE = 2
    TARGET_HUMIDITY = 4
    FAN_MODE = 8
    PRESET_MODE = 16
    SWING_MODE = 32
    TURN_OFF = 128
    TURN_ON = 256
    SWING_HORIZONTAL_MODE = 512


class ClimateAttributes(AttributesBase):
    current_humidity: float | None = Field(default=None)
    fan_mode: str | None = Field(default=None)
    fan_modes: list[str] | None = Field(default=None)
    hvac_action: HVACAction | None = Field(default=None)
    hvac_mode: HVACMode | str | None = Field(default=None, union_mode="left_to_right")
    hvac_modes: list[HVACMode] | None = Field(default=None)
    max_humidity: float | None = Field(default=None)
    max_temp: float | None = Field(default=None)
    min_humidity: float | None = Field(default=None)
    min_temp: float | None = Field(default=None)
    current_temperature: float | None = Field(default=None)
    target_temperature: float | None = Field(
        default=None, validation_alias=AliasChoices("temperature", "target_temperature")
    )
    target_temperature_high: float | None = Field(
        default=None, validation_alias=AliasChoices("target_temp_high", "target_temperature_high")
    )
    target_temperature_low: float | None = Field(
        default=None, validation_alias=AliasChoices("target_temp_low", "target_temperature_low")
    )
    temperature_unit: str | None = Field(default=None)
    precision: float | None = Field(default=None)
    preset_mode: str | None = Field(default=None)
    preset_modes: list[str] | None = Field(default=None)
    swing_mode: str | None = Field(default=None)
    swing_modes: list[str] | None = Field(default=None)
    swing_horizontal_mode: str | None = Field(default=None)
    swing_horizontal_modes: list[str] | None = Field(default=None)
    humidity: float | None = Field(default=None)
    target_humidity_step: int | None = Field(default=None)
    target_temp_step: float | None = Field(default=None)

    @property
    def supports_target_temperature(self) -> bool:
        return self.has_feature(ClimateEntityFeature.TARGET_TEMPERATURE)

    @property
    def supports_target_temperature_range(self) -> bool:
        return self.has_feature(ClimateEntityFeature.TARGET_TEMPERATURE_RANGE)

    @property
    def supports_target_humidity(self) -> bool:
        return self.has_feature(ClimateEntityFeature.TARGET_HUMIDITY)

    @property
    def supports_fan_mode(self) -> bool:
        return self.has_feature(ClimateEntityFeature.FAN_MODE)

    @property
    def supports_preset_mode(self) -> bool:
        return self.has_feature(ClimateEntityFeature.PRESET_MODE)

    @property
    def supports_swing_mode(self) -> bool:
        return self.has_feature(ClimateEntityFeature.SWING_MODE)

    @property
    def supports_turn_off(self) -> bool:
        return self.has_feature(ClimateEntityFeature.TURN_OFF)

    @property
    def supports_turn_on(self) -> bool:
        return self.has_feature(ClimateEntityFeature.TURN_ON)

    @property
    def supports_swing_horizontal_mode(self) -> bool:
        return self.has_feature(ClimateEntityFeature.SWING_HORIZONTAL_MODE)


class ClimateState(StringBaseState):
    """Representation of a Home Assistant climate state.

    See: https://www.home-assistant.io/integrations/climate/
    """

    domain: Literal["climate"]

    attributes: ClimateAttributes
