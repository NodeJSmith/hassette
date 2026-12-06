import traceback
from textwrap import indent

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
    (status events, outcome and startup reasons, execution rows) describe that root exception, as they did before
    the wrapper existed, so every helper that turns an exception into a record or a string calls this first.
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
