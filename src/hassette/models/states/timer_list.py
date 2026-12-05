from enum import IntFlag, StrEnum
from typing import Literal

from .base import AttributesBase, NumericBaseState


class TimerListService(StrEnum):
    CREATE_TIMER = "create_timer"
    PAUSE_TIMER = "pause_timer"
    UNPAUSE_TIMER = "unpause_timer"
    CANCEL_TIMER = "cancel_timer"
    FINISH_TIMER = "finish_timer"
    ADD_TIME = "add_time"
    SUBTRACT_TIME = "subtract_time"
    REMOVE_TIMER = "remove_timer"
    GET_TIMERS = "get_timers"


class TimerStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    FINISHED = "finished"
    CANCELLED = "cancelled"


class TimerListEventType(StrEnum):
    CREATED = "created"
    PAUSED = "paused"
    UNPAUSED = "unpaused"
    TIME_CHANGED = "time_changed"
    FINISHED = "finished"
    CANCELLED = "cancelled"
    REMOVED = "removed"


class TimerListEntityFeature(IntFlag):
    CREATE_TIMER = 1
    PAUSE_TIMER = 2
    CANCEL_TIMER = 4
    ADD_TIME = 8
    REMOVE_TIMER = 16
    FINISH_TIMER = 32


class TimerListAttributes(AttributesBase):
    @property
    def supports_create_timer(self) -> bool:
        return self.has_feature(TimerListEntityFeature.CREATE_TIMER)

    @property
    def supports_pause_timer(self) -> bool:
        return self.has_feature(TimerListEntityFeature.PAUSE_TIMER)

    @property
    def supports_cancel_timer(self) -> bool:
        return self.has_feature(TimerListEntityFeature.CANCEL_TIMER)

    @property
    def supports_add_time(self) -> bool:
        return self.has_feature(TimerListEntityFeature.ADD_TIME)

    @property
    def supports_remove_timer(self) -> bool:
        return self.has_feature(TimerListEntityFeature.REMOVE_TIMER)

    @property
    def supports_finish_timer(self) -> bool:
        return self.has_feature(TimerListEntityFeature.FINISH_TIMER)


class TimerListState(NumericBaseState):
    """Representation of a Home Assistant timer_list state.

    See: https://www.home-assistant.io/integrations/timer_list/
    """

    domain: Literal["timer_list"]

    attributes: TimerListAttributes
