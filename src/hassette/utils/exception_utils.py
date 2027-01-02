import traceback
from collections.abc import Sequence
from textwrap import indent
from typing import Any

from hassette.exceptions import ResourceFailedError


def get_traceback_string(exception: BaseException) -> str:
    """Get a formatted traceback string from an exception."""
    return "".join(traceback.format_exception(type(exception), exception, exception.__traceback__))


def safe_str(exception: BaseException) -> str:
    """Return ``str(exception)``, or ``"<str() failed>"`` when its ``__str__`` raises."""
    try:
        return str(exception)
    except Exception:
        return "<str() failed>"


def unwrap_failure(exception: BaseException) -> BaseException:
    """Return the root exception of an already-reported lifecycle failure, or ``exception`` itself.

    A lifecycle front door raises ``ResourceFailedError`` wrapping the exception that actually failed. Records
    (status events, outcome and startup reasons, execution rows) describe that root exception, so every helper that
    turns an exception into a record or a string calls this first.
    """
    return exception.original if isinstance(exception, ResourceFailedError) else exception


def failure_type_name(exception: BaseException) -> str:
    """The type name a record shows for ``exception``: its root's, for an already-reported lifecycle failure."""
    return type(unwrap_failure(exception)).__name__


def exception_message(exception: BaseException) -> str:
    """Return ``str(exception)`` followed by each of its ``__notes__`` on its own line.

    An already-reported lifecycle failure is described by its root exception (``unwrap_failure()``).

    ``str()`` leaves out notes added with ``add_note()``, which is where context such as a store key lives (the
    store's typed reads add one). Use this wherever an exception becomes a recorded message. Empty parts are
    skipped, so an exception with no message and no notes still returns ``""`` for callers' fallbacks. A
    ``__str__`` that raises becomes ``safe_str()``'s placeholder, so recording a failure can't fail on its message.
    """
    exception = unwrap_failure(exception)
    parts = [safe_str(exception), *(str(note) for note in getattr(exception, "__notes__", ()))]
    return "\n".join(part for part in parts if part)


def extract_exception_fields(
    exception: BaseException | None,
) -> tuple[str | None, str | None, str | None]:
    """Extract (message, type_name, traceback) from an exception's root (``unwrap_failure()``), or three Nones."""
    if exception is None:
        return None, None, None
    exception = unwrap_failure(exception)
    return exception_message(exception), type(exception).__name__, get_traceback_string(exception)


def get_short_traceback(limit: int = 1, indent_output: bool = True) -> str:
    """Get a short traceback string of the current exception. Must be called within an exception handler.

    Args:
        limit: The number of stack levels to include in the traceback.
        indent_output: Whether to indent the output for better readability.

    Returns:
        A formatted traceback string.

    """
    value = traceback.format_exc(limit=limit)
    if indent_output:
        value = indent(value, "    ")

    lines = value.splitlines()
    if lines and not lines[-1].strip():
        lines = lines[:-1]

    value = "\n".join(lines)
    return value


def validation_summary(errors: Sequence[Any]) -> str:
    """Summarize pydantic validation errors from their ``loc`` and ``msg``, without pydantic's copy of the input.

    A custom validator's ``msg`` can still quote the value, so a validator on a secret must not.
    """
    parts: list[str] = []
    for error in errors:
        location = ".".join(str(part) for part in error["loc"])  # empty when the whole model was rejected
        parts.append(f"{location}: {error['msg']}" if location else error["msg"])
    return "; ".join(parts)
