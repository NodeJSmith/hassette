from enum import StrEnum
from typing import Literal

from pydantic import Field, field_validator
from whenever import ZonedDateTime

from hassette.utils.date_utils import convert_datetime_str_to_tz

from .base import AttributesBase, BoolBaseState


class AutomationService(StrEnum):
    RELOAD = "reload"
    TOGGLE = "toggle"
    TRIGGER = "trigger"
    TURN_OFF = "turn_off"
    TURN_ON = "turn_on"


class AutomationServiceArgument(StrEnum):
    SKIP_CONDITION = "skip_condition"
    STOP_ACTIONS = "stop_actions"
    VARIABLES = "variables"


class AutomationEntityCapabilityAttribute(StrEnum):
    ID = "id"


class AutomationEntityStateAttribute(StrEnum):
    LAST_TRIGGERED = "last_triggered"
    MODE = "mode"
    CUR = "current"
    MAX = "max"


class AutomationAttributes(AttributesBase):
    id: str | None = Field(default=None)
    last_triggered: ZonedDateTime | None = Field(default=None)
    mode: str | None = Field(default=None)
    current: int | float | None = Field(default=None)
    max: int | float | None = Field(default=None)

    @field_validator("last_triggered", mode="before")
    @classmethod
    def _parse_datetime_fields(cls, value: str | ZonedDateTime | None) -> ZonedDateTime | None:
        return convert_datetime_str_to_tz(value)


class AutomationState(BoolBaseState):
    """Representation of a Home Assistant automation state.

    See: https://www.home-assistant.io/integrations/automation/
    """

    domain: Literal["automation"]

    attributes: AutomationAttributes
