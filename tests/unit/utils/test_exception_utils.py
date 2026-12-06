from collections.abc import Callable

import pytest

from hassette.core.app_lifecycle_common import failure_reason
from hassette.events.hassette import extract_exception_fields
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
