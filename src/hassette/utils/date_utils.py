from typing import TYPE_CHECKING, overload

from whenever import SYSTEM_TZ, Instant, OffsetDateTime, PlainDateTime, ZonedDateTime

from hassette.context import HASSETTE_INSTANCE
from hassette.exceptions import HassetteNotInitializedError

if TYPE_CHECKING:
    from hassette.clock import Clock


def _current_clock() -> "Clock | None":
    """Return the clock of the ``Hassette`` instance in context, or ``None`` when there is none."""
    instance = HASSETTE_INSTANCE.get(None)
    return None if instance is None else instance.clock


# whenever types its tz parameters as ``str | SYSTEM_TZ``; the sentinel is a value, so the annotation stays a string
# and pyright, which doesn't model sentinel types yet, needs the ignore.
def active_tz() -> "str | SYSTEM_TZ":  # pyright: ignore[reportInvalidTypeForm]
    """Return the instance clock's timezone, or ``SYSTEM_TZ`` when no ``Hassette`` instance is in context.

    Parsing a state model needs only a timezone, so it works without an instance.
    """
    clock = _current_clock()
    return SYSTEM_TZ if clock is None else clock.tz


def convert_utc_timestamp_to_tz(timestamp: int | float) -> ZonedDateTime:
    """Convert a UTC timestamp to a ZonedDateTime in the active timezone (see ``active_tz``)."""
    return Instant.from_timestamp(timestamp).to_tz(active_tz())


@overload
def convert_datetime_str_to_tz(value: str | ZonedDateTime) -> ZonedDateTime: ...


@overload
def convert_datetime_str_to_tz(value: None) -> None: ...


def convert_datetime_str_to_tz(value: str | ZonedDateTime | None) -> ZonedDateTime | None:
    """Convert an ISO 8601 datetime string to a ZonedDateTime in the active timezone (see ``active_tz``)."""
    if value is None or isinstance(value, ZonedDateTime):
        return value
    return OffsetDateTime.parse_iso(value).to_tz(active_tz())


def assume_tz(dt: PlainDateTime) -> ZonedDateTime:
    """Interpret a naive datetime in the active timezone (see ``active_tz``)."""
    return dt.assume_tz(active_tz(), disambiguation="compatible")


def now() -> ZonedDateTime:
    """Return the current time from the instance clock, in its timezone.

    Raises:
        HassetteNotInitializedError: If no ``Hassette`` instance is in context. Nothing supported reads the
            current time outside one, so this is a wiring bug rather than something to fall back from.
    """
    clock = _current_clock()
    if clock is None:
        raise HassetteNotInitializedError("date_utils.now() needs a Hassette instance in context to read its clock.")
    return clock.now()


def try_parse_iso(value: object) -> OffsetDateTime | None:
    """Parse an ISO 8601 timestamp string, returning ``None`` for non-strings and unparseable values."""
    if not isinstance(value, str):
        return None
    try:
        return OffsetDateTime.parse_iso(value)
    except ValueError:
        return None
