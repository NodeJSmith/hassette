"""Shape checks for Home Assistant WebSocket results, shared by ``Api`` and ``HelperClient``."""

from typing import Any


def expect_list(val: Any, context: str) -> list:
    """Assert that *val* is a list, raising TypeError with context if not.

    Uses TypeError instead of AssertionError so callers can catch it
    meaningfully, and so it survives ``python -O`` (which strips ``assert``).
    """
    if not isinstance(val, list):
        raise TypeError(f"Expected list from {context}, got {type(val).__name__}: {val!r}")
    return val


def expect_dict(val: Any, context: str) -> dict:
    """Assert that *val* is a dict, raising TypeError with context if not."""
    if not isinstance(val, dict):
        raise TypeError(f"Expected dict from {context}, got {type(val).__name__}: {val!r}")
    return val
