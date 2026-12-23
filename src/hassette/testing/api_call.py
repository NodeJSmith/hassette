"""ApiCall — record of a single API method invocation."""

import copy
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ApiCall:
    """Record of a single API method invocation.

    Arguments are recorded by parameter name, whether the app passed them by position or by keyword, so
    ``turn_on("light.kitchen")`` matches::

        recorder.assert_called("turn_on", entity_id="light.kitchen")

    Attributes:
        method: Name of the method that was called (e.g. "turn_on").
        kwargs: The call's arguments by parameter name, deep-copied when the call was made. Extra service
            data (``brightness=150``) sits alongside the named parameters. Parameters the app omitted appear
            with their default or derived value (``domain="light"``). Helper creates and
            updates instead record the params fields the app set, plus ``helper_id`` for an update; a helper
            delete records only ``helper_id``. For all three, the helper's domain is part of ``method``.
    """

    method: str
    kwargs: dict[str, Any] = field(default_factory=dict)


def snapshot(value: Any) -> Any:
    """Return a deep copy of ``value`` with mappings, lists and tuples rebuilt as plain dict, list and tuple.

    Production's ``unwrap_secrets`` also turns each mapping into a dict before sending. ``copy.deepcopy`` alone
    would reject a ``MappingProxyType`` that Home Assistant would have received without trouble. Any other value
    ``deepcopy`` rejects, such as a lock, raises.
    """
    if isinstance(value, Mapping):
        return {k: snapshot(v) for k, v in value.items()}
    if isinstance(value, list):
        return [snapshot(v) for v in value]
    if isinstance(value, tuple):
        return tuple(snapshot(v) for v in value)
    return copy.deepcopy(value)


def matches_partial(call: ApiCall, expected: dict[str, Any]) -> bool:
    """Return True if every expected key/value pair appears in the call's recorded kwargs."""
    return all(k in call.kwargs and call.kwargs[k] == v for k, v in expected.items())
