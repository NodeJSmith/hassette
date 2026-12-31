"""Trigger objects for the Hassette scheduler.

Each trigger encapsulates a scheduling strategy (fixed delay, wall-clock time,
cron expression, etc.) and exposes a uniform interface via TriggerProtocol.
"""

import typing
from logging import getLogger
from typing import Any, Literal

from whenever import Time, TimeDelta, ZonedDateTime

import hassette.utils.date_utils as date_utils
from hassette.conversion.type_registry import from_string_to_zoned_date_time
from hassette.utils.hass_utils import valid_entity_id

from .classes import CronTrigger

if typing.TYPE_CHECKING:
    from collections.abc import Callable

    from hassette.events import HassStateDict
    from hassette.types import TriggerProtocol

LOGGER = getLogger(__name__)

UNUSABLE_STATE_VALUES = frozenset({"", "unknown", "unavailable", "none", "null"})
"""Entity state strings that carry no time value."""


class _WaitingSentinel:
    """Typed sentinel returned by :class:`EntityTime` when it has no occurrence right now.

    Distinct from ``None`` (the trigger is permanently exhausted) and from a concrete
    ``ZonedDateTime`` (a real due occurrence): ``WAITING`` means "nowhere to fire right now,
    but not exhausted — the entity may report a usable time later." Only ``EntityTime``
    returns this value; every other trigger's ``first_run_time()``/``next_run_time()``
    return type never includes it.

    ``WAITING`` keeps the job registered and watched but off the due-time heap — see
    ``Job.schedule_status`` (``ScheduleStatus.WAITING``).
    """

    def __repr__(self) -> str:
        return "WAITING"


WAITING = _WaitingSentinel()
"""Singleton sentinel: an :class:`EntityTime`-triggered job has no occurrence right now."""


def parse_entity_time(value: Any, current_time: ZonedDateTime) -> ZonedDateTime | None:
    """Parse a Home Assistant state or attribute value into a ``ZonedDateTime``.

    Covers the shapes Home Assistant uses for times: offset-aware ISO strings
    (``"2026-07-28T07:00:00-05:00"``, what most sensors report), naive ISO
    date-times (``"2026-07-28 07:00:00"``, what ``input_datetime`` puts in its
    state), time-only strings (``"07:00:00"``, an ``input_datetime`` with no date
    component), and unix timestamps (the ``timestamp`` attribute on
    ``input_datetime``). Naive and time-only values are interpreted in the
    configured timezone; time-only values resolve against today's date.

    Args:
        value: The raw state or attribute value.
        current_time: The time a time-only value resolves against (its date and timezone).

    Returns:
        The parsed time, or ``None`` when the value carries none — an unavailable
        entity, an empty state, or a string in a format that is not a time.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, ZonedDateTime):
        return value
    if isinstance(value, int | float):
        return date_utils.convert_utc_timestamp_to_tz(value)
    if not isinstance(value, str):
        return None

    text = value.strip()
    if text.lower() in UNUSABLE_STATE_VALUES:
        return None

    try:
        return from_string_to_zoned_date_time(text)
    except ValueError:
        pass

    try:
        time_of_day = Time.parse_iso(text)
    except ValueError:
        LOGGER.warning("Could not parse %r as a time value", value)
        return None

    return today_at(current_time, time_of_day.hour, time_of_day.minute, time_of_day.second)


def today_at(now: ZonedDateTime, hour: int, minute: int, second: int = 0) -> ZonedDateTime:
    """Return the wall-clock time ``hour:minute:second`` on ``now``'s date, in ``now``'s timezone.

    A time that falls in a DST gap or fold resolves with ``disambiguation="compatible"``.
    """
    return ZonedDateTime(now.year, now.month, now.day, hour, minute, second, tz=now.tz_id, disambiguation="compatible")


def daily_cron_expression(hour: int, minute: int, second: int | None = None) -> str:
    """Return a cron expression that fires every day at the given wall-clock time.

    Returns the 5-field form (``minute hour dom month dow``) when ``second`` is ``None``,
    and the 6-field form with seconds appended (croniter convention) otherwise.
    """
    if second is None:
        return f"{minute} {hour} * * *"
    return f"{minute} {hour} * * * {second}"


def require_whole_second_delay(total_seconds: float, what: str) -> None:
    """Raise ``ValueError`` unless ``total_seconds`` is at least 1 second.

    Args:
        total_seconds: The delay or interval to check, in seconds.
        what: Subject used to start the error message (e.g. ``"After trigger delay"``).

    Raises:
        ValueError: If ``total_seconds`` is not positive, or is under 1 second.
    """
    if total_seconds <= 0:
        raise ValueError(f"{what} must be positive")
    if total_seconds < 1:
        raise ValueError(
            f"{what} must be at least 1 second (got {total_seconds}s); the scheduler has whole-second resolution"
        )


def parse_hh_mm(at: str, label: str) -> tuple[int, int]:
    """Parse a colon-separated 24-hour time string into hour and minute.

    Args:
        at: Time string with numeric hour and minute fields separated by ``":"``, e.g. ``"07:30"``.
            Zero-padding is not required (``"7:5"`` is accepted).
        label: Trigger name used to prefix error messages (e.g. ``"Daily"``).

    Returns:
        The ``(hour, minute)`` pair.

    Raises:
        ValueError: If the string does not contain exactly two numeric fields or the time is out of range.
    """
    format_error = ValueError(f"{label} 'at' must be 'HH:MM', got {at!r}")
    parts = at.split(":")
    if len(parts) != 2:
        raise format_error
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        raise format_error from None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"{label} 'at' time out of range: {at!r}")
    return hour, minute


class After:
    """One-shot trigger that fires once after a fixed delay.

    Accepts seconds, minutes, hours (or a combination), or a TimeDelta directly. The delay counts elapsed time, so
    a system clock change doesn't affect it.

    Args:
        seconds: Delay component in seconds.
        minutes: Delay component in minutes.
        hours: Delay component in hours.
        timedelta: Delay as a TimeDelta object. Mutually exclusive with seconds/minutes/hours.

    Raises:
        ValueError: If ``timedelta`` is combined with ``seconds``, ``minutes``, or ``hours``,
            or if the total delay is under 1 second. The scheduler has whole-second resolution,
            so fire times are rounded to the nearest second.

    Example:
        After(seconds=30)       # fires 30 seconds from now
        After(minutes=5)        # fires 5 minutes from now
        After(hours=2)          # fires 2 hours from now
        After(minutes=1, seconds=30)  # fires 90 seconds from now
    """

    def __init__(
        self,
        seconds: float = 0,
        minutes: float = 0,
        hours: float = 0,
        timedelta: TimeDelta | None = None,
    ) -> None:
        if timedelta is not None:
            if seconds or minutes or hours:
                raise ValueError("After trigger accepts either timedelta or seconds/minutes/hours, not both")
            self._delay = timedelta
        else:
            self._delay = TimeDelta(seconds=seconds, minutes=minutes, hours=hours)
        require_whole_second_delay(self._delay.total("seconds"), "After trigger delay")

    def first_run_time(self, current_time: ZonedDateTime) -> ZonedDateTime:
        """Return current_time plus the delay."""
        return current_time.add(seconds=self._delay.total("seconds")).round("second")

    def next_run_time(self, previous_run: ZonedDateTime, current_time: ZonedDateTime) -> None:
        """One-shot trigger; always returns None."""
        return

    def trigger_label(self) -> str:
        """Return ``"after"``, the UI label for a one-shot delay trigger."""
        return "after"

    def trigger_detail(self) -> str | None:
        """Return the delay in whole seconds, e.g. ``"30s"``."""
        return f"{int(self._delay.total('seconds'))}s"

    def trigger_db_type(self) -> Literal["after"]:
        """Return ``"after"``; delay triggers are stored as their own type."""
        return "after"

    def trigger_id(self) -> str:
        """Return ``after:<seconds>``, so jobs with the same delay share an identifier."""
        return f"after:{int(self._delay.total('seconds'))}"


class Once:
    """One-shot trigger that fires at a specific wall-clock time.

    Args:
        at: Target time. Accepts a ``"HH:MM"`` string (interpreted as that wall-clock
            time on the day the job is scheduled, in the configured timezone — see
            ``HassetteConfig.timezone``; falls back to the process timezone
            when unset) or a ``ZonedDateTime`` (absolute instant; timezone
            is explicit).
        if_past: Behavior when the computed fire time is in the past.
            - ``"tomorrow"`` (default): For ``"HH:MM"`` string inputs, defers to the next day.
              No effect for ``ZonedDateTime`` inputs (the absolute instant is used as-is;
              if it is in the past, the job fires immediately).
            - ``"error"``: Raises ``ValueError`` from ``schedule()`` if the computed fire time
              is in the past. Applies to both ``"HH:MM"`` and ``ZonedDateTime`` inputs.

    The fire time is resolved when the job is scheduled, not when the trigger is built, so
    one ``Once`` can be built anywhere and shared between registrations.

    Example:
        Once(at="07:00")                      # fires today at 07:00 (or tomorrow if past)
        Once(at="07:00", if_past="error")     # schedule() raises if 07:00 has already passed
    """

    def __init__(
        self,
        at: str | ZonedDateTime,
        if_past: Literal["tomorrow", "error"] = "tomorrow",
    ) -> None:
        self._if_past = if_past
        self._at: str | ZonedDateTime = at
        if isinstance(at, str):
            parse_hh_mm(at, "Once")

    def first_run_time(self, current_time: ZonedDateTime) -> ZonedDateTime:
        """Return the fire time, resolved against ``current_time`` (the time the job is registered).

        A ``"HH:MM"`` input resolves to that time today in ``current_time``'s timezone, or tomorrow when it has
        already passed and ``if_past="tomorrow"``.

        Raises:
            ValueError: If the fire time has already passed and ``if_past="error"``.
        """
        at = self._at
        if isinstance(at, str):
            hour, minute = parse_hh_mm(at, "Once")
            target = today_at(current_time, hour, minute)
            if target <= current_time:
                if self._if_past == "error":
                    raise ValueError(f"Once(at={at!r}) registered after the target time and if_past='error'")
                LOGGER.warning("Once(at=%r) registered after the target time — deferring to tomorrow.", at)
                target = target.add(days=1, disambiguation="compatible")
            return target

        if at <= current_time:
            if self._if_past == "error":
                raise ValueError(f"Once(at=<ZonedDateTime {at.format_iso()!r}>) is in the past and if_past='error'")
            LOGGER.warning(
                "Once received ZonedDateTime in the past; firing immediately — "
                "if_past='tomorrow' cannot defer an absolute instant. (at=%r)",
                at.format_iso(),
            )
        return at

    def next_run_time(self, previous_run: ZonedDateTime, current_time: ZonedDateTime) -> None:
        """One-shot trigger; always returns None."""
        return

    def trigger_label(self) -> str:
        """Return ``"once"``, the UI label for a one-shot wall-clock trigger."""
        return "once"

    def trigger_detail(self) -> str | None:
        """Return the ``"HH:MM"`` input string, or the ISO fire time for a ``ZonedDateTime`` input."""
        return self._at if isinstance(self._at, str) else self._at.format_iso()

    def trigger_db_type(self) -> Literal["once"]:
        """Return ``"once"``; wall-clock one-shot triggers are stored as their own type."""
        return "once"

    def trigger_id(self) -> str:
        """Return ``once:<HH:MM>:if_past=<policy>`` for a string input, or ``once:<ISO instant>:if_past=<policy>``.

        The ``"HH:MM"`` form is built from the parsed, zero-padded time, so ``Once("7:5")`` and ``Once("07:05")``
        share an id. The ``ZonedDateTime`` form uses the UTC instant, so the same moment in any zone shares one too.
        ``if_past`` is part of the id because ``Job.diff_fields()`` compares policy fields such as
        mode and jitter too: a same-named ``Once`` differing only in ``if_past`` must compare as changed, not
        skip past its ``if_past="error"`` check. ``trigger_detail()`` keeps the caller's original spelling.
        """
        at = self._at
        if isinstance(at, str):
            hour, minute = parse_hh_mm(at, "Once")
            when = f"{hour:02d}:{minute:02d}"
        else:
            when = at.to_instant().format_iso()
        return f"once:{when}:if_past={self._if_past}"


class Every:
    """Fixed-interval trigger with drift-resistant scheduling.

    Accepts seconds, hours, minutes, or a combination. An optional ``start``
    parameter anchors the interval grid; if omitted, the first call to
    ``first_run_time`` is used as the anchor. Without ``start`` the interval counts elapsed time, so a system
    clock change doesn't affect it. With ``start``, runs stay on the clock times it asks for.

    Args:
        seconds: Interval component in seconds.
        minutes: Interval component in minutes.
        hours: Interval component in hours.
        start: Optional ``ZonedDateTime`` anchor for the interval grid. If the
            anchor is in the past, missed intervals are skipped to produce a
            near-future run time.

    Raises:
        ValueError: If the total interval is under 1 second or not a whole number of seconds.

    Example:
        Every(hours=1)                          # every hour, anchored to first run
        Every(seconds=30, start=my_start_time)  # every 30 s, grid anchored to my_start_time
    """

    def __init__(
        self,
        seconds: float = 0,
        minutes: float = 0,
        hours: float = 0,
        start: ZonedDateTime | None = None,
    ) -> None:
        total = TimeDelta(seconds=seconds, minutes=minutes, hours=hours)
        total_seconds = total.total("seconds")
        require_whole_second_delay(total_seconds, "Every trigger interval")
        if total_seconds != int(total_seconds):
            raise ValueError("Every trigger interval must be a whole number of seconds")
        self._interval = total
        self._start = start

    @property
    def interval_seconds(self) -> float:
        """The repeat interval in seconds."""
        return self._interval.total("seconds")

    def first_run_time(self, current_time: ZonedDateTime) -> ZonedDateTime:
        """Return the first run time, aligned to the interval grid."""
        start = self._start if self._start is not None else current_time
        if start > current_time:
            return start.round("second")
        return self.advance_past(start, current_time)

    def next_run_time(self, previous_run: ZonedDateTime, current_time: ZonedDateTime) -> ZonedDateTime:
        """Return the next interval tick after previous_run that is later than current_time."""
        return self.advance_past(previous_run, current_time)

    def advance_past(self, anchor: ZonedDateTime, current_time: ZonedDateTime) -> ZonedDateTime:
        """Advance anchor by whole intervals until the result is strictly after current_time."""
        interval_secs = self._interval.total("seconds")
        elapsed = (current_time - anchor).total("seconds")
        if elapsed > 0:
            missed = int(elapsed / interval_secs)
            anchor = anchor.add(seconds=missed * interval_secs)
        result = anchor.add(seconds=interval_secs)
        # Guard: if floating-point truncation landed result at or before current_time,
        # advance one more interval. Boundary-exact slots are treated as "past."
        if result <= current_time:
            result = result.add(seconds=interval_secs)
        return result.round("second")

    def trigger_label(self) -> str:
        """Return ``"every"``, the UI label for a fixed-interval trigger."""
        return "every"

    def trigger_detail(self) -> str | None:
        """Return the interval in whole seconds, e.g. ``"3600s"``."""
        return f"{int(self.interval_seconds)}s"

    def trigger_db_type(self) -> Literal["interval"]:
        """Return ``"interval"``, the stored type for fixed-interval triggers."""
        return "interval"

    def trigger_id(self) -> str:
        """Return ``every:<seconds>``, plus ``@<ISO start>`` when a ``start`` anchor is set.

        The anchor decides which interval grid the job fires on, so two triggers with the same
        interval but different anchors get different identifiers.
        """
        base = f"every:{int(self.interval_seconds)}"
        return base if self._start is None else f"{base}@{self._start.format_iso()}"


def counts_elapsed_time(trigger: "TriggerProtocol | None") -> bool:
    """Whether ``trigger`` names an amount of time to wait, which a system clock change must not lengthen or shorten.

    True for ``After``, and for ``Every`` without ``start=``. A subclass is treated like its parent, even if it
    overrides the run-time methods. Every other trigger names times of day, and its jobs follow the clock: ``start=``
    asks for particular clock times, and any other custom trigger returns a time without saying what it meant by it.
    """
    return isinstance(trigger, After) or (isinstance(trigger, Every) and trigger._start is None)


class _CronBacked:
    """Shared behavior for triggers that delegate scheduling to a cron expression.

    Subclasses set ``_expression`` and ``_cron`` in ``__init__`` and supply their own
    ``trigger_label``/``trigger_detail``. Kept separate from ``Cron`` so that a ``Daily``
    is not an ``isinstance`` of ``Cron``.
    """

    _expression: str
    _cron: CronTrigger

    def first_run_time(self, current_time: ZonedDateTime) -> ZonedDateTime:
        """Return the first cron-grid-aligned run time after current_time."""
        return self._cron.first_run_time(current_time)

    def next_run_time(self, previous_run: ZonedDateTime, current_time: ZonedDateTime) -> ZonedDateTime:
        """Return the next cron-grid-aligned run time after previous_run that is later than current_time."""
        return self._cron.next_run_time(previous_run, current_time)

    def trigger_db_type(self) -> Literal["cron"]:
        """Return ``"cron"``, the stored type for cron-based triggers."""
        return "cron"

    def trigger_id(self) -> str:
        """Return ``cron:<expression>``, so jobs with the same schedule share an identifier."""
        return f"cron:{self._expression}"


class Daily(_CronBacked):
    """Trigger that fires once per day at a fixed wall-clock time.

    Internally delegates to a 5-field cron expression to ensure DST-correct,
    wall-clock-aligned scheduling. A time in the hour that repeats when clocks go back
    runs once, in the second pass.

    Args:
        at: Target time in ``"HH:MM"`` format (e.g. ``"07:00"``),
            interpreted in the configured timezone (see
            ``HassetteConfig.timezone``; falls back to the process timezone
            when unset).

    Example:
        Daily(at="07:00")   # fires every day at 07:00 wall-clock time
    """

    def __init__(self, at: str) -> None:
        hour, minute = parse_hh_mm(at, "Daily")
        self._expression = daily_cron_expression(hour, minute)
        self._at_str = at
        self._cron = CronTrigger(self._expression)

    def trigger_label(self) -> str:
        """Return ``"daily"``, the UI label for a once-a-day trigger."""
        return "daily"

    def trigger_detail(self) -> str | None:
        """Return the ``"HH:MM"`` string the trigger was built from."""
        return self._at_str


class Cron(_CronBacked):
    """Trigger based on an arbitrary cron expression.

    Accepts both 5-field (standard Unix cron: ``minute hour dom month dow``)
    and 6-field expressions (seconds appended as a 6th field per croniter
    convention: ``minute hour dom month dow second``).

    In the hour that repeats when clocks go back, an expression with a ``*`` in its minute or hour
    field runs in both passes. Any other runs once, in the second pass.

    Args:
        expression: A valid 5- or 6-field cron expression.

    Raises:
        ValueError: If the expression is syntactically invalid.

    Example:
        Cron("0 9 * * 1-5")    # weekdays at 09:00
        Cron("0 9 * * 1-5 0")  # weekdays at 09:00:00 (6-field)
    """

    def __init__(self, expression: str) -> None:
        self._expression = expression
        try:
            self._cron = CronTrigger(expression)
        except ValueError as exc:
            raise ValueError(f"Invalid cron expression: {expression!r}") from exc

    def trigger_label(self) -> str:
        """Return ``"cron"``, the UI label for a cron-expression trigger."""
        return "cron"

    def trigger_detail(self) -> str | None:
        """Return the cron expression as written."""
        return self._expression


class EntityTime:
    """Trigger that fires at a time read from a Home Assistant entity.

    The entity holds the schedule: a phone alarm sensor, an ``input_datetime``
    helper, or any entity whose state or attribute is a time. Whenever that value
    changes, ``Scheduler`` moves the job to the new time — no manual cancel and
    reschedule. With ``attribute=``, a change to that attribute moves the job too.

    A change replaces any pending run, as Home Assistant's own time trigger does. An
    entity that moves on to its next time once that time arrives (a phone's next-alarm
    sensor, ``sun.sun``'s ``next_*`` attributes) therefore drops a non-``daily``
    positive-``offset`` run before it fires. Use a negative offset with such entities,
    or an entity that keeps its value after the time passes, such as an
    ``input_datetime`` helper. A ``daily`` job keeps its run when the new value has the
    same time of day.

    An entity with no usable value (unavailable, ``unknown``, no alarm set) returns
    :data:`WAITING` instead of a timestamp. The job stays registered and watched — see
    ``Job.schedule_status`` (``ScheduleStatus.WAITING``) — and starts firing again as soon
    as the entity reports a time.

    Args:
        entity_id: The entity holding the time, e.g. ``"sensor.phone_next_alarm"``.
        attribute: Read the time from this attribute instead of the entity's state.
        offset: Shift the fire time. Negative values fire before the entity's time
            (``TimeDelta(minutes=-30)`` fires 30 minutes early). Without ``daily``, a
            positive offset only fires if the entity keeps its value until the run.
        daily: Keep only the time of day and fire at it every day. Without this, the
            trigger fires at the entity's absolute date and time and then waits for
            the entity to name a new one.

    Example:
        EntityTime("sensor.phone_next_alarm")
        EntityTime("input_datetime.morning_routine", offset=TimeDelta(minutes=-30), daily=True)
        EntityTime("sun.sun", attribute="next_dawn")
    """

    def __init__(
        self,
        entity_id: str,
        *,
        attribute: str | None = None,
        offset: TimeDelta | None = None,
        daily: bool = False,
    ) -> None:
        if not valid_entity_id(entity_id):
            raise ValueError(f"EntityTime entity_id must be '<domain>.<object_id>', got {entity_id!r}")
        self.entity_id = entity_id
        self.attribute = attribute
        self.offset = offset if offset is not None else TimeDelta()
        self.daily = daily
        self._state_reader: Callable[[str], HassStateDict | None] | None = None

    def __repr__(self) -> str:
        return f"EntityTime({self.trigger_detail()})"

    def bind_state_reader(self, reader: "Callable[[str], HassStateDict | None]") -> None:
        """Attach the state source used to read the entity.

        Called by ``Scheduler.schedule()`` before the first run time is computed.
        An unbound trigger resolves to :data:`WAITING`, so a trigger used
        outside the scheduler never fires rather than raising.
        """
        self._state_reader = reader

    def resolve(self, current_time: ZonedDateTime) -> "ZonedDateTime | _WaitingSentinel":
        """Return the next fire time read from the bound state source.

        Returns :data:`WAITING` when the source has no usable time right now.
        """
        if self._state_reader is None:
            LOGGER.debug("EntityTime(%s): no state reader bound", self.entity_id)
            return WAITING
        result = self.resolve_from_state(self._state_reader(self.entity_id), current_time)
        return result if result is not None else WAITING

    def resolve_from_state(self, state: "HassStateDict | None", current_time: ZonedDateTime) -> ZonedDateTime | None:
        """Return the next fire time for an explicit state, or ``None`` when there is none.

        Returns ``None`` for a state that carries no parsable time, and for an absolute
        time at or before ``current_time`` — in both cases the trigger has nowhere to fire
        until the entity changes. Treating the boundary as past keeps a restart from
        re-firing an alarm that already went off; the cost is that an entity reporting the
        current second exactly parks instead of firing, and waits for its next change.

        Taking the state as an argument lets the rescheduling path use the state carried on
        the state-change event. The scheduler's listener and the StateProxy's cache update
        are dispatched concurrently, so reading the cache there could see the old value.
        """
        if state is None:
            return None
        raw = state.get("state")
        if self.attribute is not None:
            attributes = state.get("attributes", {})
            raw = attributes.get(self.attribute)
            if self.attribute == "timestamp" and attributes.get("has_date") is False:
                # A time-only input_datetime's timestamp counts from midnight, not from 1970. Its state is the time.
                raw = state.get("state")

        parsed = parse_entity_time(raw, current_time)
        if parsed is None:
            return None

        target = parsed.add(seconds=self.offset.total("seconds"))
        if self.daily:
            # Delegate the daily rollover to cron so it stays wall-clock aligned across
            # DST transitions, the same way Daily does.
            time_of_day = target.time()
            expression = daily_cron_expression(time_of_day.hour, time_of_day.minute, time_of_day.second)
            return CronTrigger(expression).first_run_time(current_time)

        if target <= current_time:
            return None
        return target.round("second")

    def first_run_time(self, current_time: ZonedDateTime) -> "ZonedDateTime | _WaitingSentinel":
        """Return the entity's next time, or :data:`WAITING` when it has none right now."""
        return self.resolve(current_time)

    def next_run_time(
        self, previous_run: ZonedDateTime, current_time: ZonedDateTime
    ) -> "ZonedDateTime | _WaitingSentinel":
        """Re-read the entity and return its next time, or :data:`WAITING` when it has none right now.

        Never returns ``None``: the job outlives any individual fire so the entity can
        schedule it again.
        """
        return self.resolve(current_time)

    def trigger_label(self) -> str:
        """Return ``"entity_time"``, the UI label for an entity-driven trigger."""
        return "entity_time"

    def trigger_detail(self) -> str | None:
        """Return the entity ID plus any attribute, signed offset in seconds, and ``daily`` flag.

        Example: ``"sensor.phone_next_alarm -1800s daily"``.
        """
        detail = self.entity_id
        if self.attribute is not None:
            detail += f".{self.attribute}"
        offset_seconds = int(self.offset.total("seconds"))
        if offset_seconds:
            detail += f" {offset_seconds:+d}s"
        if self.daily:
            detail += " daily"
        return detail

    def trigger_db_type(self) -> Literal["custom"]:
        """Return ``"custom"``; entity-time triggers have no built-in stored type."""
        return "custom"

    def trigger_id(self) -> str:
        """Return an identifier built from the entity ID, attribute, offset, and ``daily`` flag."""
        offset_seconds = int(self.offset.total("seconds"))
        return f"entity_time:{self.entity_id}:{self.attribute or ''}:{offset_seconds}:{int(self.daily)}"
