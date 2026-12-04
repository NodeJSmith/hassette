from hassette.utils.exception_utils import exception_message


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
