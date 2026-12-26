"""How a test chooses what a write on ``FakeApi`` does: the outcomes it set, and which one a call gets.

An outcome names its calls the way an assertion does, through the matching in ``hassette.testing.api_call``.
``FakeApi`` picks a call's outcome when it records the call, and applies it at the point where the real ``Api`` would
send the write.
"""

import inspect
import json
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from unittest.mock import NonCallableMock

from pydantic import SecretStr

from hassette.api import Api
from hassette.models.services import ServiceResponse
from hassette.testing.api_call import (
    ASSERTABLE_METHODS,
    ApiCall,
    ExpectedCall,
    compare_call,
    expect_call,
    filter_calls,
)

if sys.version_info >= (3, 14):
    from annotationlib import Format

OutcomeFunction = Callable[[ApiCall], Any]
"""Called with the recorded call, and awaited if it returns an awaitable. It raises, returns a service call's response
data, or returns None for the normal answer."""

WriteOutcome = BaseException | type[BaseException] | Mapping[str, Any] | OutcomeFunction | None
"""What ``FakeApi.set_outcome`` accepts for one call. None is the normal answer."""

CheckedOutcome = BaseException | Mapping[str, Any] | OutcomeFunction | None
"""A :data:`WriteOutcome` that :func:`check_outcome` accepted, with an exception class already instantiated."""


@dataclass
class OutcomeRule:
    """One ``set_outcome`` call: which calls it covers, and what they do."""

    method: str
    expected: ExpectedCall
    outcomes: list[CheckedOutcome]
    """The single outcome, or what is left of the list."""
    repeats: bool
    """Whether the one outcome applies to every matching call. If not, each matching call uses up the next."""

    def covers(self, call: ApiCall) -> bool:
        """Return whether ``call`` is to ``method`` and matches the expected arguments, ignoring any others."""
        return bool(filter_calls([call], self.method)) and compare_call(call, self.expected, "all").is_match


@dataclass(frozen=True)
class PendingOutcome:
    """A recorded call's outcome, on its way to the transport that applies it."""

    call: ApiCall
    outcome: CheckedOutcome


class OutcomeRules:
    """Every outcome a test set, and the choice of which one a call gets."""

    def __init__(self) -> None:
        self._rules: list[OutcomeRule] = []

    def add(self, method: str, outcome: WriteOutcome | list[Any], kwargs: dict[str, Any]) -> None:
        """Check and store an outcome, as ``FakeApi.set_outcome`` describes."""
        reject_other_api_method(method)
        expected = expect_call(method, kwargs)
        repeats = not isinstance(outcome, list)
        entries = outcome if isinstance(outcome, list) else [outcome]
        checked = [check_outcome(method, entry) for entry in entries]
        self._rules.append(OutcomeRule(method, expected, checked, repeats))

    def pick(self, call: ApiCall) -> CheckedOutcome:
        """Return the newest outcome that covers ``call``, using up a list's entry; None is the normal answer."""
        for rule in reversed(self._rules):
            if rule.outcomes and rule.covers(call):
                return rule.outcomes[0] if rule.repeats else rule.outcomes.pop(0)
        return None


def reject_other_api_method(method: str) -> None:
    """Raise ``ValueError`` for an ``Api`` method that isn't a named write, such as a read.

    A name ``Api`` doesn't have passes: ``expect_call`` rejects it with a suggestion.
    """
    if method not in ASSERTABLE_METHODS and inspect.iscoroutinefunction(getattr(Api, method, None)):
        raise ValueError(
            f"set_outcome() takes named writes only, and {method!r} isn't one. If it's a read, mock it: "
            f"harness.api.{method} = AsyncMock(return_value=...), or side_effect=... to make it fail."
        )


def check_outcome(method: str, outcome: WriteOutcome) -> CheckedOutcome:
    """Return ``outcome`` ready to apply, with an exception class instantiated.

    Raises:
        TypeError: If it isn't something a call to ``method`` can do.
    """
    if isinstance(outcome, type) and issubclass(outcome, BaseException):
        try:
            return outcome()
        except TypeError as exc:
            raise TypeError(
                f"{outcome.__name__} can't be created without arguments ({exc}). Pass an instance instead."
            ) from exc
    if isinstance(outcome, Mapping):
        if method != "call_service":
            raise TypeError(
                f"{method!r} returns no service data, so its outcome can't be a mapping. "
                "Only a call_service outcome can be one."
            )
        return response_data(outcome)
    if outcome is None or isinstance(outcome, BaseException):
        return outcome
    if callable(outcome) and not isinstance(outcome, type):
        require_takes_call(outcome)
        return outcome
    raise unusable_value_error("An outcome", outcome, "an exception, a mapping of response data, a function or None")


def require_takes_call(function: OutcomeFunction) -> None:
    """Raise ``TypeError`` for a function that can't be called with the recorded call as its one argument.

    One whose signature can't be read passes: some built-in functions have none.
    """
    try:
        signature = signature_as_called(function)
    except (TypeError, ValueError):
        return
    try:
        signature.bind(None)
    except TypeError as exc:
        raise TypeError(
            f"An outcome function is called with one argument, the recorded ApiCall, and this one can't be: {exc}."
        ) from exc


def signature_as_called(function: OutcomeFunction) -> inspect.Signature:
    """Return the signature of ``function`` itself, not of one it wraps: a decorator may add or remove arguments."""
    if sys.version_info >= (3, 14):
        # The default evaluates annotations, which raises for a name imported only under TYPE_CHECKING.
        return inspect.signature(function, follow_wrapped=False, annotation_format=Format.STRING)
    return inspect.signature(function, follow_wrapped=False)


async def run_outcome(pending: PendingOutcome) -> Any:
    """Raise a call's exception, or return its response data or whatever its function returned, unchecked."""
    outcome = pending.outcome
    if isinstance(outcome, BaseException):
        raise outcome
    if not callable(outcome):
        return outcome
    result = outcome(pending.call)
    return await result if inspect.isawaitable(result) else result


def check_result(call: ApiCall, result: Any) -> dict[str, Any] | None:
    """Return what :func:`run_outcome` gave as response data of the app's own, or None for the normal answer.

    Judged by the recorded call, not the name the outcome was set under: a function set for ``turn_on`` covers
    ``call_service`` calls, which may ask for a response.

    Raises:
        TypeError: If ``call`` can't return it.
    """
    if result is None:
        return None
    if not isinstance(result, Mapping):
        raise unusable_value_error("An outcome function", result, "a mapping of response data or None", verb="return")
    if call.method != "call_service":
        raise TypeError(
            f"An outcome function returned a mapping for {call.method!r}, which returns no service data. "
            "Return None for the normal answer."
        )
    return response_data(result)


def response_data(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy of ``data`` as it would arrive from Home Assistant, which sends JSON.

    Raises:
        TypeError: If it holds a value JSON can't carry.
    """
    try:
        # json.dumps itself finds data that contains itself. Copying the data first would recurse to the limit, and
        # formatting a traceback that deep is slow enough to time out a busy machine's drain.
        return json.loads(json.dumps(data, default=json_form, allow_nan=False))
    except (TypeError, ValueError, RecursionError) as exc:
        raise TypeError(f"Response data must be what Home Assistant could send as JSON: {exc}.") from exc


def json_form(value: object) -> object:
    """``json.dumps``'s fallback: a ``SecretStr`` as its plaintext, and any other mapping as a dict."""
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, Mapping):
        return dict(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def unusable_value_error(source: str, value: Any, wanted: str, *, verb: str = "be") -> TypeError:
    """The error for a value that can't decide a call, with the fix for the likely mistakes."""
    hint = ""
    if isinstance(value, ServiceResponse):
        hint = " Give the ServiceResponse's .response instead."
    elif isinstance(value, NonCallableMock):
        hint = " To only watch calls, use AsyncMock(return_value=None), or read harness.api.calls."
    return TypeError(f"{source} must {verb} {wanted}, got {type(value).__name__}.{hint}")
