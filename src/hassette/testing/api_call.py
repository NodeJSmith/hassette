"""What ``FakeApi`` records for a write, and how an assertion or a configured outcome finds it.

A record says what the app asked Home Assistant to do, spelled with the ``Api`` method's own argument names. The same
request always gives the same record: ``turn_on("light.x")`` and the ``call_service`` call it makes are both a
``call_service`` record. An assertion may use either spelling, and :func:`expect_call` turns it into the recorded one.
``FakeApi.set_outcome`` names its calls the same way, so what is said of assertions here holds for it too.
"""

import copy
import inspect
from collections.abc import Mapping
from dataclasses import dataclass, field
from difflib import get_close_matches
from typing import Any, Literal, assert_never
from unittest.mock import ANY

from hassette.api import Api
from hassette.api.helpers import CREATE_DISPATCH, DOMAIN_DISPATCH, UPDATE_DISPATCH
from hassette.api.service_calls import NOTIFY_DOMAIN, normalize_notifier
from hassette.api.writes import SERVICE_TARGET_KEYS, ApiWrite, WsRequest, target_ids
from hassette.utils.glob_utils import is_glob

ExpectedIds = list[str] | Any
"""Expected ids under one target key. ``ANY`` means the call names at least one."""

MatchRule = Literal["all", "any", "same"]
"""How a call must match an assertion. ``all`` (``assert_called``): it names every expected id. ``any``
(``assert_not_called``): it names at least one of them. ``same`` (``assert_called_exact``): it names the same ids and
has no other arguments."""

ENTITY_WRITES = frozenset({"set_state", "delete_entity"})
"""Writes recorded with the one entity they act on as ``entity_id``."""

API_WRITES = frozenset({"call_service", "fire_event"}) | ENTITY_WRITES
"""``Api`` writes recorded under their own names."""

HELPER_WRITE_FIELDS: dict[str, frozenset[str]] = {
    **{f"create_{domain}": frozenset(params.model_fields) for params, (domain, _record) in CREATE_DISPATCH.items()},
    **{
        f"update_{domain}": frozenset(params.model_fields) | {"helper_id"}
        for params, (domain, _record) in UPDATE_DISPATCH.items()
    },
    **{f"delete_{domain}": frozenset({"helper_id"}) for domain in DOMAIN_DISPATCH},
}
"""Recorded name of each helper create, update and delete, and the arguments its record can hold. The counter actions
(``increment`` and so on) are ``call_service`` calls instead."""


@dataclass(frozen=True)
class Shortcut:
    """An ``Api`` method that sends a ``call_service`` call, as a filter over ``call_service`` records."""

    fixed: dict[str, str]
    """The ``call_service`` arguments the method sets itself. One that doesn't set ``domain`` takes it from the
    entity id."""
    service_argument: str | None = None
    """The method's own name for the ``service`` argument, when it has one."""


SHORTCUTS: dict[str, Shortcut] = {
    "turn_on": Shortcut({"service": "turn_on"}),
    "turn_off": Shortcut({"service": "turn_off"}),
    "toggle": Shortcut({"service": "toggle"}),
    "notify": Shortcut({"domain": NOTIFY_DOMAIN}, service_argument="notifier"),
}
"""Every ``Api`` write that is recorded as ``call_service``. A test fails when one is missing."""

ASSERTABLE_METHODS = API_WRITES | SHORTCUTS.keys() | HELPER_WRITE_FIELDS.keys()
"""Every method name an assertion or ``FakeApi.set_outcome`` accepts."""


@dataclass
class ApiCall:
    """Record of one write the app made.

    Attributes:
        method: ``call_service``, ``set_state``, ``fire_event``, ``delete_entity``, or a helper write such as
            ``create_input_boolean``. ``turn_on``, ``turn_off``, ``toggle`` and ``notify`` record as the
            ``call_service`` call they make.
        kwargs: The write's arguments by parameter name, copied when the call was made. For ``call_service``,
            extra service data (``brightness=150``) sits alongside the named parameters, ``target`` maps each
            target key to a list of ids (``{"entity_id": ["light.kitchen"]}``) or is None when the call names
            none, and ``wait_for_ack`` is True whenever the call waited, including for a response. Service data
            passed as None is left out, because it is never sent. Helper creates and updates hold the params
            fields the app set, and an update or delete also holds ``helper_id``.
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


def call_from_write(write: ApiWrite) -> ApiCall:
    """Build the record of one write from production's description of it."""
    operation = write.operation or ""
    target = write.target or {}
    match write.kind:
        case "call_service":
            assert isinstance(write.request, WsRequest)
            domain, _, service = operation.partition(".")
            method = "call_service"
            kwargs = {
                "domain": domain,
                "service": service,
                "target": write.target,
                "return_response": write.request.payload["return_response"],
                "wait_for_ack": write.request.wait,
                **(write.data or {}),
            }
        case "fire_event":
            method = "fire_event"
            kwargs = {"event_type": operation, "event_data": write.data}
        case "set_state":
            method = "set_state"
            kwargs = {
                "entity_id": target["entity_id"][0],
                "state": write.data["state"],
                "attributes": write.data["attributes"] or None,
            }
        case "delete_entity":
            method = "delete_entity"
            # Unlike set_state, delete_entity passes on the id as given, which may be a StrEnum.
            kwargs = {"entity_id": str(target["entity_id"][0])}
        case "helper_create":
            method = f"create_{operation}"
            kwargs = write.data or {}
        case "helper_update":
            method = f"update_{operation}"
            kwargs = {"helper_id": target["helper_id"][0], **(write.data or {})}
        case "helper_delete":
            method = f"delete_{operation}"
            kwargs = {"helper_id": target["helper_id"][0]}
        case _:
            assert_never(write.kind)
    return ApiCall(method, snapshot(kwargs))


@dataclass(frozen=True)
class ExpectedCall:
    """An assertion's arguments, spelled the way a record spells them."""

    fields: dict[str, Any]
    """Expected values by recorded name, without the target ids."""
    ids: dict[str, ExpectedIds]
    """Expected target ids by target key. ``entity_id`` of an entity write counts as a target too."""
    absent_ids: frozenset[str]
    """Target keys the assertion gave as None: the call must not name any."""
    none_is_absent: bool
    """Whether None and a missing field mean the same. They don't in a helper write, where None clears a field."""


@dataclass(frozen=True)
class Differences:
    """How a recorded call differs from an expected one."""

    missing: dict[str, Any]
    mismatched: dict[str, dict[str, Any]]
    extra: dict[str, Any]

    @property
    def count(self) -> int:
        """Number of arguments listed as missing, mismatched or extra. All the target ids together count as one."""
        return len(self.missing) + len(self.mismatched) + len(self.extra)

    @property
    def is_match(self) -> bool:
        """Whether the call satisfies the expected one, under the rule it was compared with."""
        return self.count == 0


def expect_call(method: str, kwargs: dict[str, Any], *, exact: bool = False) -> ExpectedCall:
    """Turn an assertion's method and arguments into the recorded form.

    With ``exact``, also fills in the arguments a caller may leave out of a service call: ``return_response``,
    ``wait_for_ack``, and the domain ``turn_on``, ``turn_off`` and ``toggle`` take from the entity id.

    Raises:
        ValueError: If a name or argument can't match any record, so a negative assertion would always pass.
    """
    validate_method(method)
    validate_arguments(method, kwargs)
    fields = dict(kwargs)

    if method in HELPER_WRITE_FIELDS:
        return ExpectedCall(fields, ids={}, absent_ids=frozenset(), none_is_absent=False)
    if method in ENTITY_WRITES:
        ids: dict[str, ExpectedIds] = {}
        if "entity_id" in fields:
            ids["entity_id"] = expected_ids("entity_id", fields.pop("entity_id"))
        if "attributes" in fields:
            fields["attributes"] = fields["attributes"] or None
        return ExpectedCall(fields, ids, absent_ids=frozenset(), none_is_absent=True)
    if method == "fire_event":
        if "event_data" in fields:
            fields["event_data"] = fields["event_data"] or None
        return ExpectedCall(fields, ids={}, absent_ids=frozenset(), none_is_absent=True)

    shortcut = SHORTCUTS.get(method)
    if shortcut is not None:
        if shortcut.service_argument is not None and shortcut.service_argument in fields:
            fields["service"] = expected_notifier(fields.pop(shortcut.service_argument))
        # An explicit domain=None asks for the entity's own domain, like leaving it out.
        if fields.get("domain") is None:
            fields.pop("domain", None)
        fields |= shortcut.fixed
    ids, absent_ids = pop_expected_target(fields)
    # Recorded as a bool, though the app may pass None.
    if (exact or "return_response" in fields) and fields.get("return_response") is None:
        fields["return_response"] = False
    if exact:
        if shortcut is not None and "domain" not in fields and "entity_id" in ids:
            entity_ids = ids["entity_id"]
            fields["domain"] = ANY if entity_ids is ANY else entity_ids[0].partition(".")[0]
        fields.setdefault("wait_for_ack", fields["return_response"])
    return ExpectedCall(fields, ids, absent_ids, none_is_absent=True)


def pop_expected_target(fields: dict[str, Any]) -> tuple[dict[str, ExpectedIds], frozenset[str]]:
    """Take ``target`` or the target-key keywords out of a service call's expected ``fields``.

    Returns the ids expected under each target key, and the keys the call must not name: those given as None, or
    every key when the assertion gives ``target`` as None or empty.
    """
    expected: Mapping[str, Any] = {key: fields.pop(key) for key in SERVICE_TARGET_KEYS if key in fields}
    if "target" in fields:
        target = fields.pop("target")
        if expected:
            raise ValueError(f"Give the ids in target= or as keywords ({', '.join(expected)}), not both.")
        expected = expected_target(target) or dict.fromkeys(SERVICE_TARGET_KEYS)
    ids = {key: expected_ids(key, value) for key, value in expected.items() if value is not None}
    return ids, frozenset(expected.keys() - ids.keys())


def expected_target(target: Any) -> Mapping[str, Any]:
    """Check an assertion's ``target`` argument and return it as a mapping, empty for None."""
    if target is None:
        return {}
    if target is ANY:
        raise ValueError("target=ANY isn't supported. Use entity_id=ANY to match a call that names any entity.")
    if not isinstance(target, Mapping):
        raise ValueError(f"target must map target keys to ids, e.g. {{'entity_id': 'light.kitchen'}}, got {target!r}.")
    unknown = target.keys() - set(SERVICE_TARGET_KEYS)
    if unknown:
        raise ValueError(f"Unknown target key(s) {sorted(unknown)}; expected any of {list(SERVICE_TARGET_KEYS)}.")
    return target


def expected_ids(key: str, value: Any) -> ExpectedIds:
    """Normalize one target key's expected ids as production does, rejecting any that could never match.

    ``ANY`` stays, and matches a call that names at least one id under the key.
    """
    if value is ANY:
        return value
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list | tuple) or not all(isinstance(item, str) for item in items):
        raise ValueError(f"{key} must be an id or a list of ids, got {value!r}.")
    ids = target_ids(key, value)
    if not ids:
        raise ValueError(f"{key}={value!r} names no ids. Use unittest.mock.ANY to match any id.")
    globs = [id_ for id_ in ids if is_glob(id_)]
    if globs:
        raise ValueError(
            f"{key}={value!r} looks like a glob, but recorded ids are matched literally, so it would never match. "
            "List the ids instead, or use unittest.mock.ANY to match any id."
        )
    return ids


def expected_notifier(value: Any) -> Any:
    """Normalize an expected notifier as production does. ``ANY`` stays, and matches every notifier."""
    if value is ANY:
        return value
    if not isinstance(value, str):
        raise ValueError(f"notifier must be a notify service name, got {value!r}.")
    return normalize_notifier(value)


def validate_method(method: str) -> None:
    """Reject a method name that is never recorded."""
    if method in ASSERTABLE_METHODS:
        return
    suggestions = get_close_matches(method, ASSERTABLE_METHODS, n=3, cutoff=0.5)
    hint = f" Did you mean {', '.join(repr(name) for name in suggestions)}?" if suggestions else ""
    raise ValueError(f"Unknown recorded API method {method!r}.{hint}")


def validate_arguments(method: str, kwargs: dict[str, Any]) -> None:
    """Reject an argument the method doesn't take. One that takes ``**data`` accepts any it doesn't set itself."""
    if method in HELPER_WRITE_FIELDS:
        valid = HELPER_WRITE_FIELDS[method]
    else:
        parameters = inspect.signature(getattr(Api, method)).parameters
        if any(parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()):
            fixed = SHORTCUTS[method].fixed if method in SHORTCUTS else {}
            if conflicts := sorted(kwargs.keys() & fixed.keys()):
                name = conflicts[0]
                raise ValueError(f"{method!r} always sends {name}={fixed[name]!r}; leave {name} out.")
            return
        valid = parameters.keys() - {"self"}

    unknown = sorted(kwargs.keys() - valid)
    if not unknown:
        return
    hints: list[str] = []
    for name in unknown:
        suggestions = get_close_matches(name, valid, n=1, cutoff=0.5)
        hints.append(f"{name!r} (did you mean {suggestions[0]!r}?)" if suggestions else repr(name))
    raise ValueError(f"Unknown argument(s) for {method!r}: {', '.join(hints)}")


def filter_calls(calls: list[ApiCall], method: str) -> list[ApiCall]:
    """Return the records of ``method``; a shortcut's are the ``call_service`` records it could have made."""
    shortcut = SHORTCUTS.get(method)
    if shortcut is None:
        return [call for call in calls if call.method == method]
    return [
        call
        for call in calls
        if call.method == "call_service" and all(call.kwargs[key] == value for key, value in shortcut.fixed.items())
    ]


def compare_call(call: ApiCall, expected: ExpectedCall, rule: MatchRule) -> Differences:
    """Return how ``call`` differs from ``expected``. Only ``same`` counts extra arguments."""
    recorded = dict(call.kwargs)
    # The recorded argument that holds the ids, and those ids by target key.
    ids_name = "target"
    ids: dict[str, list[str]] = {}
    if call.method == "call_service":
        ids = recorded.pop("target") or {}
    elif call.method in ENTITY_WRITES:
        ids_name = "entity_id"
        ids = {"entity_id": target_ids("entity_id", recorded.pop("entity_id"))}

    missing = {
        key: value
        for key, value in expected.fields.items()
        if key not in recorded and not (expected.none_is_absent and value is None)
    }
    mismatched = {
        key: {"expected": value, "actual": recorded[key]}
        for key, value in expected.fields.items()
        # The expected value goes first: a recorded SecretStr would compare unequal to ANY before ANY is asked.
        if key in recorded and value != recorded[key]
    }
    if not ids_match(ids, expected, rule):
        # Shows a key the call must not name as None.
        wanted = expected.ids | dict.fromkeys(sorted(expected.absent_ids))
        mismatched[ids_name] = {"expected": wanted or None, "actual": ids or None}
    extra = {
        key: value
        for key, value in recorded.items()
        if rule == "same" and key not in expected.fields and not (expected.none_is_absent and value is None)
    }
    return Differences(missing, mismatched, extra)


def ids_match(ids: dict[str, list[str]], expected: ExpectedCall, rule: MatchRule) -> bool:
    """Whether a call's target ids satisfy the expected ones under ``rule``."""
    if rule == "same":
        return ids.keys() == expected.ids.keys() and all(
            bool(ids[key]) if wanted is ANY else set(ids[key]) == set(wanted) for key, wanted in expected.ids.items()
        )
    if any(ids.get(key) for key in expected.absent_ids):
        return False
    if not expected.ids:
        return True
    included: list[bool] = []
    for key, wanted in expected.ids.items():
        named = ids.get(key, [])
        included += [bool(named)] if wanted is ANY else [id_ in named for id_ in wanted]
    return all(included) if rule == "all" else any(included)
