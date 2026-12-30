"""Event-matching predicates: domain, entity, service, and service data."""

import typing
from collections.abc import Mapping
from dataclasses import dataclass, field

from hassette.const import ANY_VALUE
from hassette.event_handling.accessors import (
    SERVICE_GETTER,
    get_domain,
    get_entity_ids,
    get_service_data_key,
)
from hassette.event_handling.conditions import Contains, EndsWith, Glob, IsIn, Present, Regex, StartsWith
from hassette.utils.glob_utils import is_glob
from hassette.utils.hass_utils import parse_entity_ids

from .combinators import _PredicateOps, join_summaries, summarize_condition
from .comparison import compare_value
from .state import ValueIs

if typing.TYPE_CHECKING:
    from hassette.events import CallServiceEvent, HassEvent
    from hassette.types import ChangeType, Predicate


SINGLE_ID_CONDITIONS = Glob | StartsWith | EndsWith | Contains | Regex | IsIn
"""Conditions that test one entity ID, so ``ServiceDataWhere`` applies them to each ID a call targets."""


def _glob_or_literal(value: str) -> str | Glob:
    """Wrap ``value`` in a Glob condition if it contains glob syntax, else return it as-is."""
    return Glob(value) if is_glob(value) else value


def _entity_condition(entity_id: str) -> str | Glob:
    """Return the condition for one entity ID or glob, lowercased because entity IDs are."""
    return _glob_or_literal(entity_id.lower())


@dataclass(frozen=True)
class _AnyEntityId:
    """Condition for a service call's raw ``entity_id`` value: matches when any ID in it satisfies ``condition``."""

    condition: "ChangeType"

    def __call__(self, value: typing.Any) -> bool:
        if not value:
            return False
        return any(compare_value(entity_id, self.condition) for entity_id in parse_entity_ids(value))


@dataclass(frozen=True)
class DomainMatches(_PredicateOps):
    """Checks if the event domain matches a specific value."""

    domain: str

    def __call__(self, value: "HassEvent", /) -> bool:
        """Return True if the event's domain matches ``domain``, as a glob when it contains glob syntax."""
        return ValueIs(source=get_domain, condition=_glob_or_literal(self.domain))(value)

    def summarize(self) -> str:
        """Return ``"domain <domain>"`` (e.g. ``"domain light"``); glob patterns are allowed."""
        return f"domain {self.domain}"


@dataclass(frozen=True)
class EntityMatches(_PredicateOps):
    """Checks if the event entity_id matches a specific value.

    A service call that targets several entities matches when any of them does.
    """

    entity_id: str

    def __call__(self, value: "HassEvent", /) -> bool:
        """Return True if an entity ID of the event matches ``entity_id``, as a glob when it contains glob syntax."""
        entity_ids = get_entity_ids(value)
        if not isinstance(entity_ids, list):
            return False
        condition = _entity_condition(self.entity_id)
        return any(compare_value(entity_id.lower(), condition) for entity_id in entity_ids)

    def summarize(self) -> str:
        """Return ``"entity <entity_id>"`` (e.g. ``"entity light.*"``); glob patterns are allowed."""
        return f"entity {self.entity_id}"


@dataclass(frozen=True)
class ServiceMatches(_PredicateOps):
    """Checks if the event service matches a specific value."""

    service: str

    def __call__(self, value: "HassEvent", /) -> bool:
        """Return True if the event's service name matches ``service``, as a glob when it contains glob syntax."""
        return ValueIs(source=SERVICE_GETTER, condition=_glob_or_literal(self.service))(value)

    def summarize(self) -> str:
        """Return ``"service <service>"`` (e.g. ``"service turn_on"``); glob patterns are allowed."""
        return f"service {self.service}"


@dataclass(frozen=True)
class ServiceDataWhere(_PredicateOps):
    """Predicate that applies a mapping of service_data conditions to a CallServiceEvent.

    For ``entity_id``, a string or a condition that tests one ID (``C.Glob``, ``C.StartsWith``, ``C.EndsWith``,
    ``C.Contains``, ``C.Regex``, ``C.IsIn``) matches when any entity the call targets matches. Any other condition gets
    the value as the caller sent it, a string or a list, so it can judge the whole target.

    Examples:
        Exact matches only

        ```python
        P.ServiceDataWhere({"entity_id": "light.kitchen", "transition": 1})
        ```

        With a callable condition

        ```python
        P.ServiceDataWhere({"brightness": lambda v: isinstance(v, int) and v >= 150})
        ```

        With globs (auto-wrapped)

        ```python
        P.ServiceDataWhere({"entity_id": "light.*"})
        ```

        Using conditions

        ```python
        P.ServiceDataWhere({"entity_id": C.Glob("switch.*")})

        P.ServiceDataWhere({"brightness": C.IsIn([100, 200, 255])})
        ```
    """

    spec: Mapping[str, "ChangeType"]
    auto_glob: bool = True
    _predicates: tuple["Predicate[CallServiceEvent]", ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        # Snapshot the caller's mapping: equality compares ``spec``, so it must match what ``_predicates`` compiled.
        object.__setattr__(self, "spec", dict(self.spec))
        preds: list[Predicate[CallServiceEvent]] = []

        for k, cond in self.spec.items():
            source = get_service_data_key(k)
            c: ChangeType
            if cond is ANY_VALUE:
                c = Present()
            elif self.auto_glob and isinstance(cond, str):
                c = _glob_or_literal(cond)
            else:
                c = cond
            if k == "entity_id" and isinstance(c, str | SINGLE_ID_CONDITIONS):
                if isinstance(cond, str):
                    c = _entity_condition(cond) if self.auto_glob else cond.lower()
                c = _AnyEntityId(c)
            preds.append(ValueIs(source=source, condition=c))

        object.__setattr__(self, "_predicates", tuple(preds))

    def __call__(self, value: "CallServiceEvent", /) -> bool:
        """Return True if every key in ``spec`` satisfies its condition in the event's service data."""
        return all(p(value) for p in self._predicates)

    def summarize(self) -> str:
        """Describe the check, which matches when every key in ``spec`` satisfies its condition in the service data.

        Returns:
            Each key's ``"<key> = <condition>"`` joined with ``" and "``, wrapped in parentheses when there are
            two or more, e.g. ``"(entity_id = light.* and brightness = 200)"``.
        """
        return join_summaries([f"{k} = {summarize_condition(v)}" for k, v in self.spec.items()], " and ")

    @classmethod
    def from_kwargs(cls, *, auto_glob: bool = True, **spec: "ChangeType") -> "ServiceDataWhere":
        """Ergonomic constructor for literal kwargs.

        Example:
            ```python
            P.ServiceDataWhere.from_kwargs(entity_id="light.*", brightness=200)
            ```
        """
        return cls(spec=spec, auto_glob=auto_glob)
