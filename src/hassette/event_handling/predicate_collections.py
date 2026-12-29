"""Flattening helpers for predicate collections passed as ``where=`` clauses."""

import typing
from collections.abc import Mapping, Sequence
from typing import Any, TypeGuard

from boltons.iterutils import is_collection

if typing.TYPE_CHECKING:
    from hassette.types import Predicate


def ensure_tuple(where: "Predicate | Sequence[Predicate]") -> tuple["Predicate", ...]:
    """Ensure the 'where' is a flat tuple of predicates, flattening *only* predicate collections.

    Recurses into any iterable except strings, bytes, mappings, and callables, which are left intact.
    """
    if is_predicate_collection(where):
        out: list[Predicate] = []
        for item in typing.cast("Sequence[Predicate | Sequence[Predicate]]", where):
            out.extend(ensure_tuple(item))
        return tuple(out)

    return (typing.cast("Predicate", where),)


def is_predicate_collection(obj: Any) -> TypeGuard[Sequence["Predicate"]]:
    """Return True for *predicate collections* we want to recurse into.

    Any iterable counts as a collection of predicates, except:
      - strings and bytes,
      - mappings (those feed ServiceDataWhere elsewhere),
      - callables (predicates are callables; don't explode them).
    """
    return is_collection(obj) and not callable(obj) and not isinstance(obj, Mapping)
