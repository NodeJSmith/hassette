from typing import Literal

from .base import DateTimeBaseState


class SceneState(DateTimeBaseState):
    """Representation of a Home Assistant scene state.

    The state is the time the scene was last activated, as a `ZonedDateTime`.

    See: https://www.home-assistant.io/integrations/scene/
    """

    domain: Literal["scene"]
