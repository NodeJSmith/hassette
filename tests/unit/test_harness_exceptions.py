"""Unit tests for the harness exception types and how reported failures become one exception (spec 169 D1, D11)."""

import pickle
from unittest.mock import Mock

import pytest

from hassette.testing import DrainTimeout, HandlerError
from hassette.testing._harness_resources import FailureReport, RecordingHassette
from hassette.testing._harness_support import failure_from_reports
from hassette.types.enums import FailureKind


def make_report(exc: BaseException, label: str) -> FailureReport:  # factory-local: harness failure report
    return FailureReport(source=Mock(), exc=exc, kind=FailureKind.RUNTIME, label=label)


def test_handler_error_is_an_exception_group() -> None:
    """HandlerError groups the original exceptions so pytest prints each traceback."""
    err = HandlerError("1 handler failure", [ValueError("boom")])
    assert isinstance(err, ExceptionGroup)


def test_split_and_subgroup_keep_the_type() -> None:
    """derive() keeps HandlerError through split() and subgroup()."""
    err = HandlerError("2 handler failures", [ValueError("a"), KeyError("b")])
    match, rest = err.split(ValueError)
    assert type(match) is HandlerError
    assert type(rest) is HandlerError
    assert type(err.subgroup(KeyError)) is HandlerError


def test_pickle_round_trip_keeps_type_and_notes() -> None:
    """pytest-xdist ships reports across processes, so the type and its members' notes must survive pickling."""
    member = ValueError("boom")
    member.add_note("handler: my_listener")
    err = HandlerError("1 handler failure", [member])

    restored = pickle.loads(pickle.dumps(err))  # noqa: S301 - round-trips a value this test built

    assert type(restored) is HandlerError
    assert restored.exceptions[0].__notes__ == ["handler: my_listener"]


def test_drain_timeout_stands_alone() -> None:
    """DrainTimeout is neither a TimeoutError nor related to HandlerError."""
    err = DrainTimeout("unused")
    assert not isinstance(err, TimeoutError)
    assert not isinstance(err, ExceptionGroup)


def test_no_reports_build_nothing() -> None:
    assert failure_from_reports([]) is None


def test_single_failure_is_still_a_group_with_one_note() -> None:
    """One failure still raises HandlerError, its member noted once with the report label."""
    exc = ValueError("boom")

    failure = failure_from_reports([make_report(exc, "handler: lights")])

    assert type(failure) is HandlerError
    assert failure.exceptions == (exc,)
    assert exc.__notes__ == ["handler: lights"]


def test_group_matches_with_raises_group() -> None:
    """The documented way to match one handler failure by its original type."""
    failure = failure_from_reports([make_report(ValueError("boom"), "job: nightly")])
    assert failure is not None

    with pytest.RaisesGroup(ValueError):
        raise failure


def test_non_exception_failure_is_raised_directly_with_the_rest_as_notes() -> None:
    """pytest.fail() in a handler can't join a group, so it is raised as is, carrying the other failures."""
    with pytest.raises(pytest.fail.Exception) as info:
        pytest.fail("from a handler")
    outcome = info.value
    other = ValueError("boom")

    failure = failure_from_reports([make_report(other, "task: a"), make_report(outcome, "handler: b")])

    assert failure is outcome
    assert outcome.__notes__[0] == "handler: b"
    assert outcome.__notes__[1].startswith("also failed: task: a:\nValueError: boom")


def test_recording_hassette_ignores_a_second_report_of_the_same_exception(test_config) -> None:
    """One task awaiting another sees the same exception object; the collector keeps one report of it."""
    hassette = RecordingHassette(test_config)
    exc = ValueError("boom")

    hassette.report_failure(hassette, exc, FailureKind.RUNTIME, label="task: inner")
    hassette.report_failure(hassette, exc, FailureKind.RUNTIME, label="task: outer")

    assert [report.label for report in hassette.failure_reports] == ["task: inner"]
