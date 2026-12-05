from enum import IntFlag, StrEnum
from typing import Literal

from pydantic import AliasChoices, Field

from .base import AttributesBase, StringBaseState


class CoverEntityCapabilityAttribute(StrEnum):
    SUPPORTED_SPEEDS = "supported_speeds"
    OPEN_TILT_POSITION = "open_tilt_position"
    CLOSED_TILT_POSITIONS = "closed_tilt_positions"
    TILT_START_ANGLE = "tilt_start_angle"
    TILT_END_ANGLE = "tilt_end_angle"


class CoverEntityStateAttribute(StrEnum):
    IS_CLOSED = "is_closed"
    CURRENT_POSITION = "current_position"
    CURRENT_TILT_POSITION = "current_tilt_position"


class CoverSpeed(StrEnum):
    FAST = "fast"
    MEDIUM = "medium"
    SLOW = "slow"


class CoverStateValue(StrEnum):
    CLOSED = "closed"
    CLOSING = "closing"
    OPEN = "open"
    OPENING = "opening"


class CoverDeviceClass(StrEnum):
    AWNING = "awning"
    BLIND = "blind"
    CURTAIN = "curtain"
    DAMPER = "damper"
    DOOR = "door"
    GARAGE = "garage"
    GATE = "gate"
    SHADE = "shade"
    SHUTTER = "shutter"
    WINDOW = "window"


class CoverService(StrEnum):
    CLOSE = "close_cover"
    CLOSE_TILT = "close_cover_tilt"
    OPEN = "open_cover"
    OPEN_TILT = "open_cover_tilt"
    SET_POSITION = "set_cover_position"
    SET_TILT_POSITION = "set_cover_tilt_position"
    STOP = "stop_cover"
    STOP_TILT = "stop_cover_tilt"
    TOGGLE = "toggle"
    TOGGLE_TILT = "toggle_cover_tilt"


class CoverServiceArgument(StrEnum):
    POSITION = "position"
    SPEED = "speed"
    TILT_POSITION = "tilt_position"


class CoverEntityFeature(IntFlag):
    OPEN = 1
    CLOSE = 2
    SET_POSITION = 4
    STOP = 8
    OPEN_TILT = 16
    CLOSE_TILT = 32
    STOP_TILT = 64
    SET_TILT_POSITION = 128
    SPEED = 256


class CoverAttributes(AttributesBase):
    current_cover_position: int | float | None = Field(
        default=None, validation_alias=AliasChoices("current_position", "current_cover_position")
    )
    current_cover_tilt_position: int | float | None = Field(
        default=None, validation_alias=AliasChoices("current_tilt_position", "current_cover_tilt_position")
    )
    device_class: CoverDeviceClass | None = Field(default=None)
    is_closed: bool | None = Field(default=None)
    is_closing: bool | None = Field(default=None)
    is_opening: bool | None = Field(default=None)
    supported_speeds: list[str] | None = Field(default=None)
    open_tilt_position: int | None = Field(default=None)
    closed_tilt_positions: list[int] | None = Field(default=None)
    tilt_start_angle: int | None = Field(default=None)
    tilt_end_angle: int | None = Field(default=None)

    @property
    def supports_open(self) -> bool:
        return self.has_feature(CoverEntityFeature.OPEN)

    @property
    def supports_close(self) -> bool:
        return self.has_feature(CoverEntityFeature.CLOSE)

    @property
    def supports_set_position(self) -> bool:
        return self.has_feature(CoverEntityFeature.SET_POSITION)

    @property
    def supports_stop(self) -> bool:
        return self.has_feature(CoverEntityFeature.STOP)

    @property
    def supports_open_tilt(self) -> bool:
        return self.has_feature(CoverEntityFeature.OPEN_TILT)

    @property
    def supports_close_tilt(self) -> bool:
        return self.has_feature(CoverEntityFeature.CLOSE_TILT)

    @property
    def supports_stop_tilt(self) -> bool:
        return self.has_feature(CoverEntityFeature.STOP_TILT)

    @property
    def supports_set_tilt_position(self) -> bool:
        return self.has_feature(CoverEntityFeature.SET_TILT_POSITION)

    @property
    def supports_speed(self) -> bool:
        return self.has_feature(CoverEntityFeature.SPEED)


class CoverState(StringBaseState):
    """Representation of a Home Assistant cover state.

    See: https://www.home-assistant.io/integrations/cover/
    """

    domain: Literal["cover"]

    attributes: CoverAttributes
