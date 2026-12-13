"""Tests for date_utils resolving the timezone and current time from the instance clock."""

from contextlib import AbstractContextManager

import pytest
from whenever import SYSTEM_TZ, PlainDateTime, ZonedDateTime, hours

import hassette.utils.date_utils as date_utils
from hassette.clock import Clock
from hassette.exceptions import HassetteNotInitializedError
from tests.support.helpers import use_instance_clock


def instance_tz(tz: str | None) -> AbstractContextManager[None]:
    """Put a stand-in Hassette instance whose clock uses ``tz`` in context."""
    return use_instance_clock(Clock(tz))


class TestNoInstance:
    def test_now_raises(self) -> None:
        with pytest.raises(HassetteNotInitializedError):
            date_utils.now()

    def test_active_tz_is_system_tz(self) -> None:
        assert date_utils.active_tz() is SYSTEM_TZ


class TestNow:
    def test_now_uses_configured_tz(self) -> None:
        with instance_tz("America/Chicago"):
            result = date_utils.now()
            assert result.tz_id == "America/Chicago"

    def test_now_uses_system_tz_when_unconfigured(self) -> None:
        with instance_tz(None):
            result = date_utils.now()
        system_tz = ZonedDateTime.now(SYSTEM_TZ).tz_id
        assert result.tz_id == system_tz

    def test_now_different_timezones_same_instant(self) -> None:
        """now() in different configured timezones represents the same instant."""
        with instance_tz("America/Chicago"):
            chicago = date_utils.now()
        with instance_tz("Europe/London"):
            london = date_utils.now()
        diff = abs((london - chicago).total("seconds"))
        assert diff < 1


class TestConvertUtcTimestamp:
    def test_uses_configured_tz(self) -> None:
        with instance_tz("America/Chicago"):
            result = date_utils.convert_utc_timestamp_to_tz(0)
            assert result.tz_id == "America/Chicago"
            assert result.hour == 18
            assert result.day == 31
            assert result.month == 12
            assert result.year == 1969

    def test_uses_system_tz_when_unconfigured(self) -> None:
        result = date_utils.convert_utc_timestamp_to_tz(0)
        system_tz = ZonedDateTime.now(SYSTEM_TZ).tz_id
        assert result.tz_id == system_tz

    def test_same_instant_regardless_of_tz(self) -> None:
        """The same timestamp maps to the same instant in different timezones."""
        ts = 1_700_000_000
        with instance_tz("America/Chicago"):
            chicago = date_utils.convert_utc_timestamp_to_tz(ts)
        with instance_tz("Asia/Tokyo"):
            tokyo = date_utils.convert_utc_timestamp_to_tz(ts)
        assert chicago.to_instant() == tokyo.to_instant()


class TestConvertDatetimeStr:
    def test_uses_configured_tz(self) -> None:
        with instance_tz("America/Chicago"):
            result = date_utils.convert_datetime_str_to_tz("2025-06-15T12:00:00+00:00")
            assert result is not None
            assert result.tz_id == "America/Chicago"
            assert result.hour == 7

    def test_uses_system_tz_when_unconfigured(self) -> None:
        result = date_utils.convert_datetime_str_to_tz("2025-06-15T12:00:00+00:00")
        assert result is not None
        system_tz = ZonedDateTime.now(SYSTEM_TZ).tz_id
        assert result.tz_id == system_tz

    def test_none_passthrough(self) -> None:
        with instance_tz("America/Chicago"):
            assert date_utils.convert_datetime_str_to_tz(None) is None

    def test_zoned_datetime_passthrough(self) -> None:
        zdt = ZonedDateTime(2025, 6, 15, 12, 0, tz="Europe/London")
        with instance_tz("America/Chicago"):
            result = date_utils.convert_datetime_str_to_tz(zdt)
            assert result is zdt

    def test_same_instant_regardless_of_tz(self) -> None:
        iso = "2025-06-15T12:00:00+00:00"
        with instance_tz("America/Chicago"):
            chicago = date_utils.convert_datetime_str_to_tz(iso)
        with instance_tz("Asia/Tokyo"):
            tokyo = date_utils.convert_datetime_str_to_tz(iso)
        assert chicago is not None
        assert tokyo is not None
        assert chicago.to_instant() == tokyo.to_instant()


class TestAssumeTz:
    def test_skipped_local_time_resolves_compatibly(self) -> None:
        """A wall time inside a spring-forward gap resolves forward instead of warning."""
        with instance_tz("America/Chicago"):
            result = date_utils.assume_tz(PlainDateTime(2026, 3, 8, 2, 30))
            assert result.hour == 3
            assert result.minute == 30

    def test_repeated_local_time_resolves_to_earlier(self) -> None:
        """A wall time repeated by fall-back resolves to the earlier (CDT) instant."""
        with instance_tz("America/Chicago"):
            result = date_utils.assume_tz(PlainDateTime(2026, 11, 1, 1, 30))
            assert result.offset == hours(-5)
