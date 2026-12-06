"""The failure channel: one ERROR per exception object per Hassette, handed to the sink once, never raising (D5)."""

import asyncio
import logging
from unittest.mock import Mock

import pytest

from hassette.core.failure_report import deliver_failure, describe_exception, report_when_done
from hassette.resources.base import Resource
from tests.support.mock_hassette import make_mock_hassette
from tests.unit.resources.conftest import ConcreteResource


class UnprintableError(Exception):
    def __str__(self) -> str:
        raise ValueError("cannot render")


class UnmarkableError(Exception):
    """Refuses new attributes, as a frozen or slotted exception does."""

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(name)


def make_owner() -> ConcreteResource:
    owner = ConcreteResource(hassette=make_mock_hassette(sealed=False))
    owner.lifecycle_logger.setLevel(logging.DEBUG)
    return owner


def make_owner_with_sink() -> tuple[ConcreteResource, Mock]:
    owner = make_owner()
    sink = Mock()
    owner.hassette.failure_sink = sink
    return owner, sink


def owner_records(caplog: pytest.LogCaptureFixture, owner: Resource) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == owner.lifecycle_logger.name]


async def test_one_error_with_traceback_through_the_owners_logger(caplog: pytest.LogCaptureFixture) -> None:
    owner = make_owner()
    exc = RuntimeError("boom")

    with caplog.at_level(logging.DEBUG):
        deliver_failure(owner.hassette, owner, exc)

    [record] = owner_records(caplog, owner)
    assert record.levelno == logging.ERROR
    assert "RuntimeError: boom" in record.getMessage()
    assert record.exc_info is not None
    assert record.exc_info[1] is exc


async def test_a_second_report_of_the_same_exception_is_debug_and_skips_the_sink(
    caplog: pytest.LogCaptureFixture,
) -> None:
    owner, sink = make_owner_with_sink()
    exc = RuntimeError("once")

    with caplog.at_level(logging.DEBUG):
        deliver_failure(owner.hassette, owner, exc)
        deliver_failure(owner.hassette, owner, exc)

    assert [r.levelno for r in owner_records(caplog, owner)] == [logging.ERROR, logging.DEBUG]
    sink.assert_called_once_with(owner, exc)


async def test_the_same_exception_is_reported_once_to_each_hassette() -> None:
    """A reused exception object (a shared test fixture) reaches every harness's sink, not only the first."""
    first, second = make_owner(), make_owner()
    first.hassette.failure_sink, second.hassette.failure_sink = Mock(), Mock()
    exc = RuntimeError("shared")

    deliver_failure(first.hassette, first, exc)
    deliver_failure(second.hassette, second, exc)
    deliver_failure(second.hassette, second, exc)

    first.hassette.failure_sink.assert_called_once_with(first, exc)
    second.hassette.failure_sink.assert_called_once_with(second, exc)


async def test_distinct_exceptions_are_each_reported() -> None:
    owner, sink = make_owner_with_sink()

    deliver_failure(owner.hassette, owner, RuntimeError("a"))
    deliver_failure(owner.hassette, owner, RuntimeError("a"))

    assert sink.call_count == 2


async def test_a_raising_sink_is_logged_on_the_fallback_logger_not_raised(caplog: pytest.LogCaptureFixture) -> None:
    owner = make_owner()
    owner.hassette.failure_sink = Mock(side_effect=RuntimeError("sink broke"))

    with caplog.at_level(logging.ERROR, logger="hassette.failure_report"):
        deliver_failure(owner.hassette, owner, ValueError("original"))

    [fault] = [r for r in caplog.records if r.name == "hassette.failure_report"]
    assert "ValueError" in fault.getMessage()
    assert fault.exc_info is not None
    assert str(fault.exc_info[1]) == "sink broke"


async def test_an_exception_whose_str_raises_is_still_reported() -> None:
    owner, sink = make_owner_with_sink()
    exc = UnprintableError()

    deliver_failure(owner.hassette, owner, exc)

    sink.assert_called_once_with(owner, exc)


async def test_the_note_is_added_by_the_report_that_logs() -> None:
    owner = make_owner()
    exc = RuntimeError("boom")

    deliver_failure(owner.hassette, owner, exc, note="in handler kitchen")

    assert exc.__notes__ == ["in handler kitchen"]


async def test_a_duplicate_report_drops_its_note() -> None:
    owner = make_owner()
    exc = RuntimeError("boom")

    deliver_failure(owner.hassette, owner, exc, note="first site")
    deliver_failure(owner.hassette, owner, exc, note="second site")

    assert exc.__notes__ == ["first site"]


async def test_an_exception_that_cant_be_marked_is_still_reported() -> None:
    owner, sink = make_owner_with_sink()
    exc = UnmarkableError("frozen")

    deliver_failure(owner.hassette, owner, exc, note="in handler kitchen")

    sink.assert_called_once_with(owner, exc)


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (RuntimeError("boom"), "RuntimeError: boom"),
        (RuntimeError(), "RuntimeError"),
        (UnprintableError(), "UnprintableError: <str() failed>"),
    ],
)
def test_describe_exception(exc: BaseException, expected: str) -> None:
    assert describe_exception(exc) == expected


async def test_report_when_done_reports_a_failure_but_not_cancellation_or_success() -> None:
    owner = make_owner()
    report = Mock()
    owner.hassette.report_failure = report
    crash = RuntimeError("held task failed")

    async def fail() -> None:
        raise crash

    failed = asyncio.create_task(fail())
    cancelled = asyncio.create_task(asyncio.sleep(3600))
    succeeded = asyncio.create_task(asyncio.sleep(0))
    for task in (failed, cancelled, succeeded):
        report_when_done(task, owner)
    cancelled.cancel()
    await asyncio.wait([failed, cancelled, succeeded])
    await asyncio.sleep(0)

    report.assert_called_once_with(owner, crash, note=None)
