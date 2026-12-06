from collections.abc import Callable

import pytest

from hassette.core.app_lifecycle_common import failure_reason
from hassette.events.hassette import extract_exception_fields
from hassette.exceptions import ResourceFailedError
from hassette.resources.operations import shutdown_hook_outcome
from hassette.utils.exception_utils import exception_message
from hassette.utils.service_utils import describe_error
from tests.support.helpers import UnprintableError


def test_exception_message_without_notes_is_str() -> None:
    assert exception_message(ValueError("boom")) == "boom"


def test_exception_message_appends_each_note_on_its_own_line() -> None:
    exc = ValueError("boom")
    exc.add_note("first")
    exc.add_note("second")

    assert exception_message(exc) == "boom\nfirst\nsecond"


def test_exception_message_skips_an_empty_message() -> None:
    exc = TimeoutError()
    exc.add_note("while reading 'k'")

    assert exception_message(exc) == "while reading 'k'"
    assert exception_message(TimeoutError()) == ""


@pytest.mark.parametrize(
    "to_message",
    [
        pytest.param(lambda exc: extract_exception_fields(exc)[0], id="extract_exception_fields"),
        pytest.param(failure_reason, id="failure_reason"),
        pytest.param(describe_error, id="describe_error"),
    ],
)
def test_recorded_messages_include_exception_notes(to_message: Callable[[BaseException], str | None]) -> None:
    exc = ValueError("boom")
    exc.add_note("reading store key 'k'")

    message = to_message(exc)

    assert message is not None
    assert "boom" in message
    assert "reading store key 'k'" in message


def test_exception_message_survives_an_unprintable_exception() -> None:
    exc = UnprintableError()
    exc.add_note("while reading 'k'")

    assert exception_message(exc) == "<str() failed>\nwhile reading 'k'"


def wrapped(root: Exception) -> ResourceFailedError:
    """``root``, raised so it has a traceback, wrapped as a lifecycle front door raises it."""
    try:
        raise root
    except Exception as exc:
        error = ResourceFailedError("my.App", "initialize", exc)
        error.__cause__ = exc
        return error


@pytest.mark.parametrize(
    "to_record",
    [
        pytest.param(lambda exc: extract_exception_fields(exc)[:2], id="extract_exception_fields"),
        pytest.param(failure_reason, id="failure_reason"),
        pytest.param(describe_error, id="describe_error"),
        pytest.param(exception_message, id="exception_message"),
        pytest.param(lambda exc: shutdown_hook_outcome("my.App", (exc,)).reason, id="shutdown_hook_outcome"),
    ],
)
def test_records_describe_a_wrapped_failure_by_its_root(to_record: Callable[[BaseException], object]) -> None:
    """A front door's ``ResourceFailedError`` is recorded as its root exception was before the wrapper (D4)."""
    root = ValueError("bad config")

    assert to_record(wrapped(root)) == to_record(root)


def test_failure_reason_of_a_wrapped_empty_message_names_the_root_type() -> None:
    assert failure_reason(wrapped(TimeoutError())) == "TimeoutError"


def test_status_event_traceback_of_a_wrapped_failure_is_the_roots() -> None:
    wrapper = wrapped(ValueError("bad config"))

    traceback_text = extract_exception_fields(wrapper)[2]

    assert traceback_text is not None
    assert "ResourceFailedError" not in traceback_text
    assert "ValueError: bad config" in traceback_text
