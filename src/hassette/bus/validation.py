"""Argument checks shared by ``Bus`` and its mixins."""

import typing

from hassette.exceptions import ListenerNameRequiredError
from hassette.utils.func_utils import callable_name

if typing.TYPE_CHECKING:
    from hassette.types import HandlerType


def require_name(name: str | None, handler: "HandlerType", topic: str) -> None:
    """Raise if a registration's ``name`` is empty.

    Raises:
        ListenerNameRequiredError: If ``name`` is ``None`` or an empty string.
    """
    if not name:
        raise ListenerNameRequiredError(handler_method=callable_name(handler), topic=topic)
