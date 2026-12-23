"""Tests for the track_execution() async context manager."""

import asyncio
import traceback as tb_module
from unittest.mock import patch

import pytest
from hassette_wire import ExecutionStatus

from hassette.exceptions import DependencyError, DependencyInjectionError, HassetteError, ResourceFailedError
from hassette.utils.execution import MAX_TRACEBACK_SIZE, ExecutionResult, track_execution


async def fail_like_a_front_door(root: Exception) -> None:
    """Raise ``root``'s already-reported wrapper, as an awaited ``initialize()`` does when it fails."""
    try:
        raise root
    except Exception as exc:
        raise ResourceFailedError("my.App", "initialize", exc) from exc


class TestExecutionResult:
    def test_defaults(self) -> None:
        result = ExecutionResult()
        assert result.status is None
        assert result.duration_ms == 0.0
        assert result.error_message is None
        assert result.error_type is None
        assert result.monotonic_start == 0.0

    def test_is_success(self) -> None:
        result = ExecutionResult(status=ExecutionStatus.SUCCESS)
        assert result.is_success is True

    def test_is_error(self) -> None:
        result = ExecutionResult(status=ExecutionStatus.ERROR)
        assert result.is_error is True

    def test_is_cancelled(self) -> None:
        result = ExecutionResult(status=ExecutionStatus.CANCELLED)
        assert result.is_cancelled is True


class TestTrackExecution:
    async def test_success_path(self) -> None:
        async with track_execution() as result:
            pass  # no error

        assert result.status is ExecutionStatus.SUCCESS
        assert result.duration_ms >= 0.0
        assert result.monotonic_start > 0.0
        assert result.error_message is None
        assert result.error_type is None

    async def test_error_path(self) -> None:
        with pytest.raises(ValueError, match="boom"):
            async with track_execution() as result:
                raise ValueError("boom")

        assert result.status is ExecutionStatus.ERROR
        assert result.error_message == "boom"
        assert result.error_type == "ValueError"
        assert result.duration_ms >= 0.0

    async def test_error_message_includes_exception_notes(self) -> None:
        exc = ValueError("boom")
        exc.add_note("reading store key 'k'")

        with pytest.raises(ValueError, match="boom"):
            async with track_execution() as result:
                raise exc

        assert result.error_message == "boom\nreading store key 'k'"

    async def test_cancelled_path(self) -> None:
        with pytest.raises(asyncio.CancelledError):
            async with track_execution() as result:
                raise asyncio.CancelledError()

        assert result.status is ExecutionStatus.CANCELLED
        assert result.duration_ms >= 0.0

    async def test_always_reraises(self) -> None:
        with pytest.raises(RuntimeError):
            async with track_execution() as result:
                raise RuntimeError("fail")

        assert result.status is ExecutionStatus.ERROR

    async def test_timing_is_reasonable(self) -> None:
        async with track_execution() as result:
            await asyncio.sleep(0.05)

        # At least 50ms, which rules out seconds, and under 5000, which rules out microseconds
        assert result.duration_ms >= 40.0
        assert result.duration_ms < 5000.0

    async def test_monotonic_start_is_set(self) -> None:
        async with track_execution() as result:
            pass

        assert result.monotonic_start > 0.0

    async def test_hassette_error_subclass(self) -> None:
        """Verify that HassetteError subclasses are properly tracked."""
        with pytest.raises(DependencyInjectionError):
            async with track_execution() as result:
                raise DependencyInjectionError("bad sig")

        assert result.status is ExecutionStatus.ERROR
        assert result.error_type == "DependencyInjectionError"
        assert result.error_message == f"bad sig\n  Suggestion: {DependencyInjectionError.suggestion}"

    async def test_known_errors_suppresses_traceback(self) -> None:
        """known_errors=(DependencyError,) produces error_traceback=None for DependencyError."""
        with pytest.raises(DependencyError):
            async with track_execution(known_errors=(DependencyError,)) as result:
                raise DependencyError("missing dep")

        assert result.status is ExecutionStatus.ERROR
        assert result.error_type == "DependencyError"
        assert result.error_message == "missing dep"
        assert result.error_traceback is None

    async def test_unknown_error_preserves_traceback(self) -> None:
        """known_errors=(DependencyError,) preserves traceback for non-matching exceptions."""
        with pytest.raises(ValueError, match="oops"):
            async with track_execution(known_errors=(DependencyError,)) as result:
                raise ValueError("oops")

        assert result.status is ExecutionStatus.ERROR
        assert result.error_type == "ValueError"
        assert result.error_traceback is not None
        assert "ValueError" in result.error_traceback

    async def test_known_errors_subclass_also_suppressed(self) -> None:
        """Subclass of a known error type is also suppressed (isinstance semantics)."""
        with pytest.raises(DependencyInjectionError):
            async with track_execution(known_errors=(HassetteError,)) as result:
                raise DependencyInjectionError("bad sig")

        assert result.status is ExecutionStatus.ERROR
        assert result.error_type == "DependencyInjectionError"
        assert result.error_traceback is None

    async def test_known_errors_empty_tuple_preserves_all(self) -> None:
        """Default known_errors=() preserves traceback for all exceptions."""
        with pytest.raises(RuntimeError):
            async with track_execution() as result:
                raise RuntimeError("fail")

        assert result.status is ExecutionStatus.ERROR
        assert result.error_traceback is not None
        assert "RuntimeError" in result.error_traceback

    async def test_awaited_front_door_failure_is_recorded_by_its_root(self) -> None:
        """A handler that awaited a failed front door records the root, traceback kept despite known_errors (D4)."""
        with pytest.raises(ResourceFailedError):
            async with track_execution(known_errors=(HassetteError,)) as result:
                await fail_like_a_front_door(ValueError("bad config"))

        assert result.error_type == "ValueError"
        assert result.error_message == "bad config"
        assert result.error_traceback is not None
        assert "ValueError: bad config" in result.error_traceback
        assert isinstance(result.exc, ResourceFailedError), "error handlers still receive the wrapper"

    async def test_awaited_front_door_dependency_failure_is_a_di_failure(self) -> None:
        with pytest.raises(ResourceFailedError):
            async with track_execution(known_errors=(DependencyError,)) as result:
                raise ResourceFailedError("my.App", "initialize", DependencyError("missing dep"))

        assert result.is_di_failure is True
        assert result.error_traceback is None


class TestExecutionResultExc:
    async def test_execution_result_exc_populated_on_exception(self) -> None:
        """Exc is set to the raised exception in the except Exception branch."""
        exc = ValueError("fail")

        with pytest.raises(ValueError, match="fail"):
            async with track_execution() as result:
                raise exc

        assert result.exc is exc

    async def test_execution_result_exc_none_on_success(self) -> None:
        """Exc is None when execution completes successfully."""
        async with track_execution() as result:
            pass

        assert result.exc is None

    async def test_execution_result_exc_none_on_cancelled(self) -> None:
        """Exc is None when execution is cancelled — CancelledError is not an Exception."""
        with pytest.raises(asyncio.CancelledError):
            async with track_execution() as result:
                raise asyncio.CancelledError()

        assert result.exc is None

    async def test_execution_result_exc_populated_on_timeout(self) -> None:
        """Exc is populated when the deadline expires — TimeoutError is captured for error handlers."""
        with pytest.raises(TimeoutError):
            async with track_execution(timeout=0.01) as result:
                await asyncio.sleep(10)

        assert isinstance(result.exc, TimeoutError)


class TestTrackExecutionTracebackCap:
    """Verify traceback truncation at 8 KB."""

    async def test_traceback_cap_under_limit(self) -> None:
        """Short traceback is not truncated."""
        with pytest.raises(RuntimeError):
            async with track_execution() as result:
                raise RuntimeError("short error")

        assert result.error_traceback is not None
        assert "... [truncated]" not in result.error_traceback

    async def test_traceback_cap_over_limit(self) -> None:
        """Traceback exceeding 8192 bytes is truncated with suffix."""
        # Produce a traceback longer than 8192 bytes
        long_tb = "x" * (MAX_TRACEBACK_SIZE + 100) + "\nTraceback line"

        with pytest.raises(RuntimeError), patch.object(tb_module, "format_exc", return_value=long_tb):
            async with track_execution() as result:
                raise RuntimeError("long error")

        assert result.error_traceback is not None
        assert result.error_traceback.endswith("\n... [truncated]")
        assert len(result.error_traceback) == MAX_TRACEBACK_SIZE + len("\n... [truncated]")

    async def test_traceback_cap_exactly_at_limit(self) -> None:
        """Traceback exactly at 8192 bytes is NOT truncated."""
        exact_tb = "y" * MAX_TRACEBACK_SIZE

        with pytest.raises(RuntimeError), patch.object(tb_module, "format_exc", return_value=exact_tb):
            async with track_execution() as result:
                raise RuntimeError("exact limit")

        assert result.error_traceback is not None
        assert "... [truncated]" not in result.error_traceback
        assert len(result.error_traceback) == MAX_TRACEBACK_SIZE
