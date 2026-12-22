"""Turning a registration's ``where=`` argument into one predicate and the invoker that calls it."""

import typing
from dataclasses import dataclass
from typing import Any

from hassette.di import CallableInvoker, TypeMatcher, build_injection_plan
from hassette.utils.func_utils import callable_stable_name, is_async_callable
from hassette.utils.type_utils import get_typed_signature

from .classes import Job

if typing.TYPE_CHECKING:
    from collections.abc import Sequence

    from hassette.types.types import SchedulerPredicate


_SCHEDULER_MATCHERS = (TypeMatcher(Job),)


def build_predicate_invoker(predicate: "SchedulerPredicate") -> CallableInvoker:
    """Build a ``CallableInvoker`` for a single predicate using the shared DI layer.

    A callable whose signature cannot be inspected (some builtins, C callables) falls
    back to an empty invoker and is dispatched with zero arguments.

    Raises:
        TypeError: If the predicate is async, or an annotation on it cannot be resolved.
        DependencyInjectionError: If the signature has ``*args`` or positional-only
            parameters.
    """
    if is_async_callable(predicate):
        raise TypeError(f"Scheduler predicates must be synchronous; got async callable {predicate!r}")

    try:
        sig = get_typed_signature(predicate)
    except ValueError:
        return CallableInvoker(())

    plan = build_injection_plan(sig, _SCHEDULER_MATCHERS)
    return CallableInvoker(plan)


@dataclass(frozen=True)
class _AllPredicates:
    """Combinator that ANDs a sequence of predicates, the scheduler's analog of the bus's ``AllOf``.

    Each member carries its own pre-built DI invoker, so sequence members have the same
    contract as a single ``where=`` predicate: a ``Job``-annotated parameter
    receives the job, and unannotated members are called with zero arguments. Frozen so
    two instances built from the same predicate functions compare equal — ``if_exists=``
    collision detection relies on this (see ``Job.matches``).
    """

    predicates: tuple[tuple["SchedulerPredicate", CallableInvoker], ...]

    def __call__(self, job: Job) -> bool:
        available: dict[type, Any] = {Job: job}
        return all(pred(**invoker.invoke(available)) for pred, invoker in self.predicates)

    def summarize(self) -> str:
        """Human-readable description for telemetry, mirroring ``AllOf.summarize`` on the bus."""
        return " and ".join(callable_stable_name(pred) for pred, _ in self.predicates)


def resolve_where_predicate(
    where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None",
) -> tuple["SchedulerPredicate | None", CallableInvoker | None]:
    """Normalize a ``where=`` clause into a stored predicate and its DI invoker.

    Returns a ``(predicate, invoker)`` tuple:

    - ``where=None`` -> ``(None, None)``.
    - A single callable is stored directly. Its signature is inspected once via the
      shared DI layer to build a ``CallableInvoker`` that resolves kwargs at dispatch
      time. A parameter annotated as ``Job`` receives the job; unannotated
      predicates are called with zero arguments.
    - A sequence of predicates collapses into an ``_AllPredicates`` combinator that ANDs
      the results. Each member must be synchronous and keeps the single-predicate
      contract (a ``Job``-annotated member receives the job). The returned
      invoker injects the job into the combinator itself.
    """
    if where is None:
        return None, None

    if callable(where):
        return where, build_predicate_invoker(where)

    pairs = tuple((pred, build_predicate_invoker(pred)) for pred in where)
    combined = _AllPredicates(pairs)
    return combined, build_predicate_invoker(combined)
