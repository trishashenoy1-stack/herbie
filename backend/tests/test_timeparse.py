"""Date/time words -> a moment. Reference "now": Saturday 2026-12-19 09:00 UTC."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from herbie.timeparse import TimeParseError, parse_duration, parse_when

NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)  # a Saturday


def when(text: str, now: datetime = NOW, tz=UTC):
    return parse_when(text, now, tz)


@pytest.mark.parametrize(
    ("text", "minutes"),
    [("10 min", 10), ("10 minutes", 10), ("in 10 minutes", 10), ("1h 30m", 90),
     ("2 hours", 120), ("90 sec", 1.5)],
)  # fmt: skip
def test_durations(text, minutes):
    w = when(text)
    assert w.at == NOW + timedelta(minutes=minutes)
    assert not w.all_day


def test_parse_duration_ignores_non_durations():
    assert parse_duration("monday") is None


@pytest.mark.parametrize(
    ("text", "day"),
    [("monday", "2026-12-21"), ("by Monday", "2026-12-21"), ("tomorrow", "2026-12-20"),
     ("today", "2026-12-19"), ("saturday", "2026-12-26"),  # a plain weekday is never today
     ("this saturday", "2026-12-19"), ("in 3 days", "2026-12-22"),
     ("in 2 weeks", "2027-01-02"), ("2026-12-31", "2026-12-31")],
)  # fmt: skip
def test_days_are_all_day_at_nine(text, day):
    w = when(text)
    assert w.all_day
    assert w.at.date().isoformat() == day
    assert w.at.hour == 9


def test_a_day_with_a_time():
    w = when("tomorrow 5pm")
    assert not w.all_day
    assert w.at == datetime(2026, 12, 20, 17, 0, tzinfo=UTC)


def test_clock_time_alone_rolls_to_tomorrow_when_past():
    assert when("5pm").at == datetime(2026, 12, 19, 17, 0, tzinfo=UTC)
    assert when("8am").at == datetime(2026, 12, 20, 8, 0, tzinfo=UTC)


def test_ambiguous_bare_numbers_ask():
    with pytest.raises(TimeParseError, match="am or pm"):
        when("tomorrow at 5")


@pytest.mark.parametrize(
    "text", ["", "someday", "whenever the stars align", "2026-02-30", "yesterday"]
)
def test_unreadable_or_past_is_an_error_not_a_guess(text):
    with pytest.raises(TimeParseError):
        when(text)


def test_an_explicit_past_datetime_is_rejected():
    with pytest.raises(TimeParseError):
        when("2026-12-01 10:00")


def test_the_local_zone_decides_what_day_it_is():
    # 02:00 UTC Saturday is still Friday evening in Los Angeles.
    la = ZoneInfo("America/Los_Angeles")
    now = datetime(2026, 12, 19, 2, 0, tzinfo=UTC)
    w = when("tomorrow", now, la)
    assert w.at.astimezone(la).date().isoformat() == "2026-12-19"


def test_a_year_is_too_far_for_a_timer():
    with pytest.raises(TimeParseError):
        when("1000 days")
