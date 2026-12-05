from enum import StrEnum
from typing import Literal

from pydantic import Field

from .base import AttributesBase, StringBaseState


class GroupService(StrEnum):
    RELOAD = "reload"
    REMOVE = "remove"
    SET = "set"


class GroupServiceArgument(StrEnum):
    ADD_ENTITIES = "add_entities"
    ALL = "all"
    ENTITIES = "entities"
    ICON = "icon"
    NAME = "name"
    OBJECT_ID = "object_id"
    REMOVE_ENTITIES = "remove_entities"


class GroupEntityStateAttribute(StrEnum):
    AUTO = "auto"
    ENTITY_ID = "entity_id"
    ORDER = "order"


class GroupAttributes(AttributesBase):
    entity_id: list[str] | None = Field(default=None)
    order: int | None = Field(default=None)
    auto: bool | None = Field(default=None)


class GroupState(StringBaseState):
    """Representation of a Home Assistant group state.

    See: https://www.home-assistant.io/integrations/group/
    """

    domain: Literal["group"]

    attributes: GroupAttributes
