"""Find public plain ``def``s that return an awaitable but aren't marked with ``inspect.markcoroutinefunction``.

The mark is what lets ``create_autospec`` (and ``hassette.testing.make_app``'s doubles) make an awaitable
``AsyncMock`` for a method. A method that returns a coroutine, an awaitable or a ``RegistrationHandle`` without it
gives users a ``MagicMock`` they can't ``await``.
"""

import collections.abc
import inspect
import sys
import types
import typing

from hassette.utils.await_guard import RegistrationHandle

#: Returned by ``resolve_return_annotation`` for a function with no return annotation.
NO_ANNOTATION = object()

#: Text prefixes of a return annotation that can't be evaluated (it names a ``TYPE_CHECKING``-only import).
AWAITABLE_ANNOTATION_PREFIXES = (
    "Coroutine[",
    "collections.abc.Coroutine[",
    "Awaitable[",
    "collections.abc.Awaitable[",
    "RegistrationHandle",
)


def is_plain_def(method: types.FunctionType) -> bool:
    """Whether ``method`` is written as a plain ``def``, marked or not.

    Reads the code object's ``CO_COROUTINE`` flag: ``inspect.iscoroutinefunction`` is True for a marked plain def.
    """
    return not method.__code__.co_flags & inspect.CO_COROUTINE


def resolve_return_annotation(method: object) -> object:
    """The return annotation of ``method``, evaluated in the module that defines it.

    Reads the raw annotation rather than ``get_type_hints``, which evaluates every parameter annotation too and
    fails on a ``TYPE_CHECKING``-only name. The defining module, not the class's: ``Api``'s methods live on mixins
    in sibling modules. A string annotation that can't be evaluated is returned as the string. Returns
    ``NO_ANNOTATION`` when there is none.
    """
    annotations = getattr(method, "__annotations__", {})
    if "return" not in annotations:
        return NO_ANNOTATION
    return_ann = annotations["return"]
    if not isinstance(return_ann, str):
        return return_ann
    module = sys.modules.get(getattr(method, "__module__", ""))
    if module is None:
        return return_ann
    try:
        return eval(return_ann, vars(module))  # noqa: S307 — resolving a module annotation
    except Exception:
        return return_ann


def is_awaitable_annotation(return_ann: object) -> bool:
    """Whether a resolved return annotation names a coroutine, an awaitable or a ``RegistrationHandle``."""
    if isinstance(return_ann, str):
        return return_ann.startswith(AWAITABLE_ANNOTATION_PREFIXES)
    origin = typing.get_origin(return_ann) or return_ann
    if origin in (typing.Union, types.UnionType):
        return any(is_awaitable_annotation(arg) for arg in typing.get_args(return_ann))
    if origin in (collections.abc.Coroutine, collections.abc.Awaitable):
        return True
    return isinstance(origin, type) and issubclass(origin, RegistrationHandle)


def unmarked_awaitable_defs(cls: type) -> list[str]:
    """Public plain ``def``s on ``cls`` that need the mark and don't have it.

    A def needs it when its return annotation is awaitable (a union with an awaitable member counts), or when it
    has none: an unannotated def can't be told apart, so it's reported until it's annotated. Walks ``dir(cls)``,
    inherited methods included, unlike the ``own_members`` guards in ``test_forgotten_await_completeness.py``: an
    inherited unmarked def gives a double the same unawaitable mock as one defined on the class.
    """
    unmarked = []
    for name in dir(cls):
        if name.startswith("_"):
            continue
        method = inspect.getattr_static(cls, name)
        if not inspect.isfunction(method) or inspect.iscoroutinefunction(method):
            continue
        return_ann = resolve_return_annotation(method)
        if return_ann is NO_ANNOTATION or is_awaitable_annotation(return_ann):
            unmarked.append(name)
    return sorted(unmarked)
