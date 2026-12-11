from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

import meteorjson
from pydantic import SecretStr
from whenever import Date, Instant, PlainDateTime, ZonedDateTime


def json_dump(data: Any) -> str:
    """Serialize data to a JSON string with meteorjson, stringifying values it cannot encode natively."""
    return meteorjson.dumps(data, default=str).decode("utf-8")


def unwrap_secrets(value: Any) -> Any:
    """Return *value* with every ``SecretStr`` replaced by its plaintext, recursing into mappings, lists and tuples.

    Used when building a message for Home Assistant, which needs the real value. Containers are copied, never
    mutated, so the caller's payload (and anything logged or recorded from it) keeps the masked ``SecretStr``.
    """
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, Mapping):
        return {k: unwrap_secrets(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [unwrap_secrets(v) for v in value]
    return value


def format_time_param(value: PlainDateTime | ZonedDateTime | Date | str) -> str:
    """Format a date or time value as a request parameter string.

    Returns:
        The value as a string; a ``ZonedDateTime`` is rendered with a fixed UTC offset instead of a timezone name.
    """
    if isinstance(value, ZonedDateTime):
        return str(value.to_fixed_offset())
    return str(value)


def clean_kwargs(**kwargs: Any) -> dict[str, Any]:
    """Normalize request parameters and drop empty ones.

    Booleans become ``"true"``/``"false"``, dates and times become ISO strings, ints, floats and strings pass
    through unchanged, and other objects are stringified. ``None`` and blank strings are dropped at every depth,
    inside mappings and lists as well as at the top level.
    """

    def clean_value(val: Any) -> Any:
        if val is None:
            return None

        if isinstance(val, bool):
            return str(val).lower()

        if isinstance(val, ZonedDateTime):
            return format_time_param(val)

        if isinstance(val, PlainDateTime | Instant | Date):
            return val.format_iso()

        if isinstance(val, int | float | str):
            if isinstance(val, str) and not val.strip():
                return None
            return val

        if isinstance(val, datetime):
            return val.isoformat()

        if isinstance(val, Mapping):
            return {k: cleaned for k, v in val.items() if (cleaned := clean_value(v)) is not None}

        if isinstance(val, Iterable) and not isinstance(val, str | bytes):
            return [cleaned for v in val if (cleaned := clean_value(v)) is not None]

        return str(val)

    return {k: cleaned for k, v in kwargs.items() if (cleaned := clean_value(v)) is not None}
