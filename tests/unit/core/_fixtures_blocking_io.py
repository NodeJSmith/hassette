"""Blocking-IO watchdog and monkeypatch-guard mock factories for tests/unit/core/."""

import time
from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest

from hassette.context import CURRENT_EXECUTION, use
from hassette.core.execution_context import ExecutionMarker
from hassette.types.enums import BlockingIOBehavior


def make_blocking_io_hassette(
    *,
    behavior: BlockingIOBehavior | None = None,
    watchdog_enabled: bool = True,
    lag_threshold_seconds: float = 0.10,
    capture_stack_on_block: bool = False,
    dev_mode: bool = True,
    deep_detection_enabled: bool | None = None,
    allow_deep_detection_in_prod: bool = False,
) -> MagicMock:
    """Minimal mock Hassette for blocking-IO guard and watchdog tests."""
    cfg = MagicMock()
    cfg.dev_mode = dev_mode
    cfg.blocking_io.watchdog_enabled = watchdog_enabled
    cfg.blocking_io.lag_threshold_seconds = lag_threshold_seconds
    cfg.blocking_io.capture_stack_on_block = capture_stack_on_block
    cfg.blocking_io.deep_detection_enabled = deep_detection_enabled
    cfg.blocking_io.allow_deep_detection_in_prod = allow_deep_detection_in_prod
    cfg.blocking_io.behavior = behavior
    cfg.apps.manifests = {}
    h = MagicMock()
    h.config = cfg
    h.app_handler.get.return_value = None
    # resolve_blocking_io_behavior falls through two hops: per-app → global.
    # None here forces the fallthrough to the global path.
    h.app_config.blocking_io_behavior = None
    h.hassette.config.blocking_io.behavior = behavior
    return h


def make_marker_executor(*, app_key: str | None = "test_app", execution_id: str = "exec-test") -> MagicMock:
    """Build a mock executor and make an execution of ``app_key`` current, as ``bind_execution_context`` does.

    Modules that call this use the ``restore_current_execution`` fixture.
    """
    marker = ExecutionMarker(
        app_key=app_key, instance_name=None, execution_id=execution_id, started_at=time.monotonic()
    )
    CURRENT_EXECUTION.set(marker)
    executor = MagicMock()
    executor.current_execution = marker
    return executor


@pytest.fixture
def restore_current_execution() -> Iterator[None]:
    """Undo ``make_marker_executor``'s context change for the next test."""
    with use(CURRENT_EXECUTION, None):
        yield
