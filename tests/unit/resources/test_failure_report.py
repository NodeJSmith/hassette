"""The failure channel: one ERROR and one sink call per report, never raising (spec 170 D5, spec 171)."""

import asyncio
import logging
from unittest.mock import Mock

import pytest

from hassette.exceptions import ResourceFailedError
from hassette.resources.base import Resource
from hassette.resources.failure_report import deliver_failure, describe_exception, report_when_done
from tests.support.helpers import UnprintableError
from tests.support.mock_hassette import make_mock_hassette
from tests.unit.resources.conftest import ConcreteResource


class UnmarkableError(Exception):
    """Refuses new attributes (``add_note()`` among them), as a frozen or slotted exception does."""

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


async def test_every_report_logs_and_reaches_the_sink(caplog: pytest.LogCaptureFixture) -> None:
    """Nothing de-duplicates: one failure path has one reporter, so a second call is a second report."""
    owner, sink = make_owner_with_sink()
    exc = RuntimeError("twice")

    with caplog.at_level(logging.DEBUG):
        deliver_failure(owner.hassette, owner, exc)
        deliver_failure(owner.hassette, owner, exc)

    assert [r.levelno for r in owner_records(caplog, owner)] == [logging.ERROR, logging.ERROR]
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


async def test_an_exception_that_refuses_its_note_is_still_reported() -> None:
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
        (ResourceFailedError("my.App", "initialize", ValueError("bad config")), "ValueError: bad config"),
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


async def test_an_already_reported_failure_logs_one_warning_with_the_sites_note(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A ``ResourceFailedError`` gets one WARNING naming the failed resource and the note (spec 172 D3)."""
    owner, sink = make_owner_with_sink()
    exc = ResourceFailedError("garage.Door", "initialize", RuntimeError("relay stuck"))

    with caplog.at_level(logging.DEBUG):
        deliver_failure(owner.hassette, owner, exc, note="the service stays down")

    [record] = owner_records(caplog, owner)
    assert record.levelno == logging.WARNING
    message = record.getMessage()
    assert "garage.Door failed to initialize (RuntimeError)" in message
    assert message.endswith("; the service stays down")
    assert record.exc_info is None
    sink.assert_not_called()
    assert not getattr(exc, "__notes__", None), "the shared instance other awaiters hold isn't mutated"
