from enum import StrEnum
from typing import Literal

from pydantic import Field, field_validator
from whenever import ZonedDateTime

from hassette.utils.date_utils import convert_datetime_str_to_tz

from .base import AttributesBase, StringBaseState


class SunEntityStateAttribute(StrEnum):
    AZIMUTH = "azimuth"
    ELEVATION = "elevation"
    RISING = "rising"
    NEXT_DAWN = "next_dawn"
    NEXT_DUSK = "next_dusk"
    NEXT_MIDNIGHT = "next_midnight"
    NEXT_NOON = "next_noon"
    NEXT_RISING = "next_rising"
    NEXT_SETTING = "next_setting"


class SunAttributes(AttributesBase):
    next_dawn: ZonedDateTime | None = Field(default=None)
    next_dusk: ZonedDateTime | None = Field(default=None)
    next_midnight: ZonedDateTime | None = Field(default=None)
    next_noon: ZonedDateTime | None = Field(default=None)
    next_rising: ZonedDateTime | None = Field(default=None)
    next_setting: ZonedDateTime | None = Field(default=None)
    elevation: float | None = Field(default=None)
    azimuth: float | None = Field(default=None)
    rising: bool | None = Field(default=None)

    @field_validator(
        "next_dawn", "next_dusk", "next_midnight", "next_noon", "next_rising", "next_setting", mode="before"
    )
    @classmethod
    def _parse_datetime_fields(cls, value: str | ZonedDateTime | None) -> ZonedDateTime | None:
        return convert_datetime_str_to_tz(value)


class SunState(StringBaseState):
    """Representation of a Home Assistant sun state.

    See: https://www.home-assistant.io/integrations/sun/
    """

    domain: Literal["sun"]

    attributes: SunAttributes
