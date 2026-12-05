from typing import Literal

from pydantic import Field

from .base import AttributesBase, StringBaseState


class PersonAttributes(AttributesBase):
    editable: bool | None = Field(default=None)
    id: str | None = Field(default=None)
    device_trackers: list[str] | None = Field(default=None)
    in_zones: list[str] | None = Field(default=None)
    latitude: float | None = Field(default=None)
    longitude: float | None = Field(default=None)
    gps_accuracy: int | float | None = Field(default=None)
    source: str | None = Field(default=None)
    user_id: str | None = Field(default=None)
    entity_picture: str | None = Field(default=None)


class PersonState(StringBaseState):
    """Representation of a Home Assistant person state.

    See: https://www.home-assistant.io/integrations/person/
    """

    domain: Literal["person"]

    attributes: PersonAttributes
