"""Value comparison, ``where=`` normalization, and the checks that reject unusable conditions and async predicates."""

import typing
from inspect import isawaitable
from typing import Any

from hassette.const import NOT_PROVIDED
from hassette.event_handling.conditions import coerce_to_literal_type
from hassette.event_handling.predicate_collections import ensure_tuple, is_predicate_collection
from hassette.exceptions import UnableToConvertValueError
from hassette.types import WhereClause
from hassette.utils.func_utils import is_async_callable

from .combinators import AllOf, Guard, Not, _PredicateCombinator

if typing.TYPE_CHECKING:
    from collections.abc import Callable

    from hassette.types import ChangeType, ComparisonCondition, Predicate


def compare_value(actual: Any, condition: "ChangeType") -> bool:
    """Compare an actual value against a condition.

    Args:
        actual: The actual value to compare.
        condition: The condition to compare against. Can be a literal value or a callable.

    Returns:
        True if the actual value matches the condition, False otherwise.

    Behavior:
        - If condition is NOT_PROVIDED, treat as 'no constraint' (True).
        - If condition is a non-callable, compare for equality only. A string ``actual`` is first coerced to a
          bool or numeric condition's type (see ``coerce_to_literal_type``); a string that cannot be coerced does
          not match. Wrap the literal in ``C.Exact`` to compare the raw value instead.
        - If condition is a callable, call and ensure bool.
        - Async/coroutine predicates are explicitly disallowed (raise).

    Note:
        This function does not handle collections any differently than other literals — it compares
        them for equality only. Use specific conditions like IsIn/NotIn/Intersects for collection membership tests.
    """
    if condition is NOT_PROVIDED:
        return True

    if not callable(condition):
        try:
            return coerce_to_literal_type(actual, condition) == condition
        except UnableToConvertValueError:
            return False

    if is_async_callable(condition):
        raise TypeError("Async predicates are not supported; make the condition synchronous.")

    result = typing.cast("Callable[[Any], bool]", condition)(actual)

    if isawaitable(result):
        raise TypeError("Predicate returned an awaitable; make it return bool.")

    if not isinstance(result, bool):
        raise TypeError(f"Predicate must return bool, got {type(result)}")
    return result


def compare_change(old: Any, new: Any, condition: "ComparisonCondition") -> Any:
    """Return the result of calling ``condition`` with an old and a new value.

    Unlike ``compare_value``, a non-bool result is returned as-is for the caller to treat as truthy or falsy, so a
    condition such as ``lambda old, new: old and new > old`` is valid.

    Raises:
        TypeError: If ``condition`` returns an awaitable, which would always be truthy.
    """
    result = condition(old, new)
    if isawaitable(result):
        raise TypeError("Comparison condition returned an awaitable; make it return bool.")
    return result


def reject_unusable_condition(owner: str, condition: object, *, takes_old_and_new: bool = False) -> None:
    """Raise ``TypeError`` when ``condition`` is a class or an async callable, neither of which can match correctly.

    ``bool`` is the one class allowed, because calling it with a value returns a ``bool``. It can't be called with
    two values, so it is rejected when ``takes_old_and_new`` is set.

    Args:
        owner: Name of the predicate class holding the condition, used in the error message.
        condition: The literal or callable the predicate was given.
        takes_old_and_new: Whether the predicate calls ``condition`` with an old and a new value.
    """
    if condition is bool:
        if takes_old_and_new:
            raise TypeError(f"{owner} was passed bool, which takes one value; pass a callable taking (old, new).")
        return
    if isinstance(condition, type):
        name = condition.__name__
        raise TypeError(f"{owner} was passed the class {name}; pass an instance instead, e.g. {name}().")
    if is_async_callable(condition):
        raise TypeError(f"{owner} was passed the async callable {condition!r}; make the condition synchronous.")


def reject_async_predicate(pred: Any) -> None:
    """Raise ``TypeError`` if ``pred`` or any predicate nested inside a combinator is an async callable.

    Descends into ``AllOf``/``AnyOf`` members, ``Not.predicate`` and ``Guard.fn``, so composition with
    ``&``/``|``/``~`` cannot hide an async callable whose coroutine would always be truthy at dispatch. Any new
    predicate that wraps another must be added to this walk, unless it subclasses ``_PredicateCombinator``.
    """
    if is_async_callable(pred):
        raise TypeError(f"Bus predicates must be synchronous; got async callable {pred!r}")
    if isinstance(pred, _PredicateCombinator):
        for child in pred.predicates:
            reject_async_predicate(child)
    elif isinstance(pred, Not):
        reject_async_predicate(pred.predicate)
    elif isinstance(pred, Guard):
        reject_async_predicate(pred.fn)


def normalize_where(where: WhereClause) -> "Predicate | None":
    """Normalize a 'where' clause into a single Predicate, or None.

    Rejects async callables at registration time, including inside collections and nested combinators.

    - If where is None → None
    - If where is a predicate collection (list/tuple/set/...) → AllOf wrapping flattened members
    - Otherwise (a single predicate) → where
    """
    if where is None:
        return None

    if is_predicate_collection(where):
        normalized: Predicate = AllOf(ensure_tuple(where))
    else:
        normalized = typing.cast("Predicate", where)

    reject_async_predicate(normalized)
    return normalized
