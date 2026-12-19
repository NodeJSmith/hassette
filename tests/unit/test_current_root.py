"""The current root: one process-wide value, readable from every context and thread (spec 179 D5)."""

import contextvars
import threading
from typing import cast
from unittest.mock import MagicMock

import pytest

from hassette import Hassette, context
from hassette.exceptions import HassetteNotInitializedError, RootNotCurrentError


def make_root(name: str) -> Hassette:
    return cast("Hassette", MagicMock(name=name))


def test_a_current_root_is_visible_from_a_fresh_context() -> None:
    root = make_root("root")

    with context.use_hassette(lambda: root):
        seen = contextvars.Context().run(context.try_get_hassette)

    assert seen is root


def test_a_current_root_is_visible_from_a_worker_thread() -> None:
    root = make_root("root")
    seen: list[Hassette | None] = []

    with context.use_hassette(lambda: root):
        worker = threading.Thread(target=lambda: seen.append(context.try_get_hassette()))
        worker.start()
        worker.join()

    assert seen == [root]


def test_the_previous_root_is_restored_on_exit() -> None:
    outer, inner = make_root("outer"), make_root("inner")

    with context.use_hassette(lambda: outer):
        with context.use_hassette(lambda: inner):
            assert context.get_hassette() is inner
        assert context.get_hassette() is outer


def test_overlapping_roots_that_exit_out_of_order_leave_no_root_behind() -> None:
    """Concurrent harnesses overlap; whichever exits first, the other stays current, and none is left after."""
    first_scope = context.use_hassette(lambda: make_root("first"))
    second_scope = context.use_hassette(lambda: make_root("second"))
    first_scope.__enter__()
    second = second_scope.__enter__()

    first_scope.__exit__(None, None, None)
    assert context.get_hassette() is second
    second_scope.__exit__(None, None, None)

    assert context.try_get_hassette() is None


def test_the_previous_root_stays_current_when_build_raises() -> None:
    outer = make_root("outer")

    def fail() -> Hassette:
        raise RuntimeError("build failed")

    with context.use_hassette(lambda: outer):
        with pytest.raises(RuntimeError, match="build failed"), context.use_hassette(fail):
            pass
        assert context.get_hassette() is outer


def test_get_hassette_raises_with_no_current_root() -> None:
    assert context.try_get_hassette() is None
    with pytest.raises(HassetteNotInitializedError):
        context.get_hassette()


def test_require_current_names_a_missing_root() -> None:
    with pytest.raises(RootNotCurrentError, match="no root is current"):
        context.require_current(make_root("root"))


def test_require_current_names_another_current_root() -> None:
    with context.use_hassette(lambda: make_root("other")), pytest.raises(RootNotCurrentError, match="another"):
        context.require_current(make_root("root"))


def test_require_current_accepts_the_current_root() -> None:
    root = make_root("root")
    with context.use_hassette(lambda: root):
        context.require_current(root)
