from typing import Any, ClassVar, Literal

from pydantic import Field
from whenever import Instant, Time, ZonedDateTime

from hassette.utils.date_utils import convert_utc_timestamp_to_tz

from .base import AttributesBase, BaseState, BoolBaseState, DateTimeBaseState, NumericBaseState, StringBaseState


class InputAttributesBase(AttributesBase):
    """Base attributes class for all input states."""

    editable: bool | None = Field(default=None)


class InputBooleanState(BoolBaseState):
    """Representation of a Home Assistant input_boolean state.

    See: https://www.home-assistant.io/integrations/input_boolean/
    """

    domain: Literal["input_boolean"]

    attributes: InputAttributesBase


class InputButtonState(DateTimeBaseState):
    """Representation of a Home Assistant input_button state.

    See: https://www.home-assistant.io/integrations/input_button/
    """

    domain: Literal["input_button"]

    attributes: InputAttributesBase


class InputDatetimeAttributes(InputAttributesBase):
    has_date: bool | None = Field(default=None)
    has_time: bool | None = Field(default=None)
    year: int | None = Field(default=None)
    month: int | None = Field(default=None)
    day: int | None = Field(default=None)
    hour: int | None = Field(default=None)
    minute: int | None = Field(default=None)
    second: int | None = Field(default=None)
    timestamp: float | None = Field(default=None)
    """Unix timestamp of the value, or seconds since midnight when the helper holds only a time."""

    @property
    def timestamp_as_instant(self) -> Instant | None:
        """``timestamp`` as an ``Instant``, or ``None`` if it isn't set or the helper holds only a time.

        For a date with no time, this is midnight in Home Assistant's timezone.
        """
        if self.timestamp is None or self.has_date is False:
            return None
        return Instant.from_timestamp(self.timestamp)

    @property
    def timestamp_as_datetime(self) -> ZonedDateTime | None:
        """``timestamp_as_instant`` as a ``ZonedDateTime`` in the active timezone, or ``None`` when that is ``None``."""
        if self.timestamp is None or self.has_date is False:
            return None
        return convert_utc_timestamp_to_tz(self.timestamp)


class InputDatetimeState(BaseState[ZonedDateTime | Time | None]):
    """Representation of a Home Assistant input_datetime state.

    ``value`` is a ``Time`` when the helper holds only a time, and a ``ZonedDateTime`` otherwise. A date with
    no time becomes midnight.

    See: https://www.home-assistant.io/integrations/input_datetime/
    """

    value_type: ClassVar[type[Any] | tuple[type[Any], ...]] = (ZonedDateTime, Time, type(None))

    domain: Literal["input_datetime"]

    attributes: InputDatetimeAttributes


class InputNumberAttributes(InputAttributesBase):
    max: int | float | None = Field(default=None)
    initial: int | float | None = Field(default=None)
    step: int | float | None = Field(default=None)
    mode: str | None = Field(default=None)
    min: int | float | None = Field(default=None)


class InputNumberState(NumericBaseState):
    """Representation of a Home Assistant input_number state.

    See: https://www.home-assistant.io/integrations/input_number/
    """

    domain: Literal["input_number"]

    attributes: InputNumberAttributes


class InputSelectAttributes(InputAttributesBase):
    options: list[str] = Field(default_factory=list)


class InputSelectState(StringBaseState):
    """Representation of a Home Assistant input_select state.

    See: https://www.home-assistant.io/integrations/input_select/
    """

    domain: Literal["input_select"]

    attributes: InputSelectAttributes


class InputTextAttributes(InputAttributesBase):
    min: int | float | None = Field(default=None)
    max: int | float | None = Field(default=None)
    pattern: str | None = Field(default=None)
    mode: str | None = Field(default=None)


class InputTextState(StringBaseState):
    """Representation of a Home Assistant input_text state.

    See: https://www.home-assistant.io/integrations/input_text/
    """

    domain: Literal["input_text"]

    attributes: InputTextAttributes
