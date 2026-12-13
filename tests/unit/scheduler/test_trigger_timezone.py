"""Tests that scheduler triggers resolve HH:MM in the timezone of the ``now`` they are given."""

from whenever import ZonedDateTime

from hassette.scheduler.triggers import Daily, Once


class TestOnceTimezone:
    def test_once_resolves_in_the_given_now_tz(self) -> None:
        """Once(at='07:00') resolves in the timezone of the ``now`` it is given."""
        fake_now = ZonedDateTime(2025, 8, 18, 6, 0, 0, tz="America/Chicago")

        trigger = Once(at="07:00")
        fire_time = trigger.first_run_time(fake_now)

        assert fire_time.tz_id == "America/Chicago"
        assert fire_time.hour == 7
        assert fire_time.minute == 0

    def test_once_target_in_dst_gap_resolves_compatibly(self) -> None:
        """Once(at=...) on a spring-forward day with a skipped wall time shifts forward instead of warning."""
        fake_now = ZonedDateTime(2026, 3, 8, 0, 30, 0, tz="America/Chicago")

        fire_time = Once(at="02:30").first_run_time(fake_now)

        assert (fire_time.hour, fire_time.minute) == (3, 30)

    def test_once_deferred_into_dst_gap_resolves_compatibly(self) -> None:
        """Deferring a past Once(at=...) to tomorrow lands in tomorrow's gap without warning."""
        fake_now = ZonedDateTime(2026, 3, 7, 3, 0, 0, tz="America/Chicago")

        fire_time = Once(at="02:30").first_run_time(fake_now)

        assert (fire_time.day, fire_time.hour, fire_time.minute) == (8, 3, 30)


class TestDailyTimezone:
    def test_daily_resolves_in_the_given_now_tz(self) -> None:
        """Daily(at='07:00') resolves in the timezone of the ``now`` it is given."""
        current = ZonedDateTime(2025, 8, 18, 6, 0, 0, tz="America/Chicago")

        trigger = Daily(at="07:00")
        fire_time = trigger.first_run_time(current)

        assert fire_time.tz_id == "America/Chicago"
        assert fire_time.hour == 7
        assert fire_time.minute == 0

    def test_daily_next_day_when_past(self) -> None:
        """Daily(at='07:00') schedules for tomorrow when current time is past 07:00."""
        current = ZonedDateTime(2025, 8, 18, 8, 0, 0, tz="America/Chicago")

        trigger = Daily(at="07:00")
        fire_time = trigger.first_run_time(current)

        assert fire_time.day == 19
        assert fire_time.hour == 7
