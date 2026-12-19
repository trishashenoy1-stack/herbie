"""Turn "monday", "tomorrow 5pm", "in 10 minutes", "2026-12-21" into a moment in time.

The assistant never does date arithmetic itself: a small local model gets it wrong. It
passes the user's words through and this module resolves them, deterministically, against
the local clock. Anything it can't read raises :class:`TimeParseError` (the assistant then
asks the user to rephrase instead of guessing).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

ALL_DAY_HOUR = 9  # all-day things (a task "due Monday") announce themselves at 09:00

WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}  # fmt: skip

_UNIT_SECONDS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
}  # fmt: skip

_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)\s*([a-z]+)")
_DAYS_AHEAD = re.compile(r"^in\s+(\d+)\s*(day|days|week|weeks)$")
_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[t\s]+(.*))?$")
_DAY_WORD = re.compile(
    r"^(?:(this|next)\s+)?(" + "|".join(sorted(WEEKDAYS, key=len, reverse=True)) + r")\b\s*(.*)$"
)
_CLOCK = re.compile(r"^(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?$")
MAX_DURATION = timedelta(days=366)


class TimeParseError(ValueError):
    pass


@dataclass(frozen=True)
class When:
    at: datetime  # timezone-aware, in the local zone
    all_day: bool  # a date with no time of day: ``at`` is 09:00 that day


def _clock(text: str) -> time | None:
    """'5pm', '17:30', 'at 9:05 am', 'noon' -> time; '' -> None."""
    text = text.strip()
    if not text:
        return None
    if text == "noon":
        return time(12, 0)
    if text == "midnight":
        return time(0, 0)
    m = _CLOCK.match(text)
    if not m:
        raise TimeParseError(f"I couldn't read the time '{text}'.")
    hour, minute, meridiem = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if meridiem:
        if not 1 <= hour <= 12:
            raise TimeParseError(f"'{text}' isn't a valid time.")
        hour = hour % 12 + (12 if meridiem.startswith("p") else 0)
    elif m.group(2) is None and hour <= 12 and not text.startswith("at") and ":" not in text:
        raise TimeParseError(f"Is '{text}' am or pm?")  # a bare "5" is ambiguous
    if hour > 23 or minute > 59:
        raise TimeParseError(f"'{text}' isn't a valid time.")
    return time(hour, minute)


def parse_duration(text: str) -> timedelta | None:
    """'10 min', 'in 2 hours', '1h 30m', '90 seconds' -> timedelta; None if not a duration."""
    body = re.sub(r"^in\s+", "", text.strip().lower())
    body = re.sub(r"\band\b|,", " ", body).strip()
    if not body:
        return None
    total, pos = 0.0, 0
    for m in re.finditer(r"\s*(\d+(?:\.\d+)?)\s*([a-z]+)\s*", body):
        if m.start() != pos or m.group(2) not in _UNIT_SECONDS:
            return None
        total += float(m.group(1)) * _UNIT_SECONDS[m.group(2)]
        pos = m.end()
    if pos != len(body) or total <= 0:
        return None
    return timedelta(seconds=total)


def parse_when(text: str, now: datetime, tz: tzinfo) -> When:
    """Resolve ``text`` against ``now`` (any zone) in zone ``tz``."""
    raw = " ".join(text.lower().replace(",", " ").split())
    raw = re.sub(r"^(?:by|on|due|before)\s+", "", raw)  # "by monday" -> "monday"
    if not raw:
        raise TimeParseError("When should that be?")
    local_now = now.astimezone(tz)
    today = local_now.date()

    duration = parse_duration(raw)
    if duration is not None:
        if duration > MAX_DURATION:
            raise TimeParseError("That's too far away.")
        return When((local_now + duration).replace(microsecond=0), all_day=False)

    day: date | None = None
    rest = raw
    if m := _ISO_DATE.match(raw):
        try:
            day = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            raise TimeParseError(f"'{raw}' isn't a real date.") from None
        rest = m.group(4) or ""
    elif raw.startswith("today"):
        day, rest = today, raw[len("today") :]
    elif raw.startswith("tomorrow"):
        day, rest = today + timedelta(days=1), raw[len("tomorrow") :]
    elif m := _DAYS_AHEAD.match(raw):
        n = int(m.group(1)) * (7 if m.group(2).startswith("week") else 1)
        day, rest = today + timedelta(days=n), ""
    elif m := _DAY_WORD.match(raw):
        target = WEEKDAYS[m.group(2)]
        ahead = (target - today.weekday()) % 7
        if m.group(1) == "this":
            pass  # today if it is that weekday, otherwise the coming one
        elif ahead == 0:
            ahead = 7  # "monday" on a Monday means next Monday
        day, rest = today + timedelta(days=ahead), m.group(3)

    at_time = _clock(re.sub(r"^(at|by)\s+", "", rest.strip()) if rest.strip() else "")
    if day is None:
        if at_time is None:
            raise TimeParseError(f"I couldn't read '{text}' as a date or time.")
        moment = datetime.combine(today, at_time, tzinfo=tz)
        if moment <= local_now:  # "5pm" at 6pm means tomorrow
            moment = datetime.combine(today + timedelta(days=1), at_time, tzinfo=tz)
        return When(moment, all_day=False)

    if at_time is None:
        return When(datetime.combine(day, time(ALL_DAY_HOUR), tzinfo=tz), all_day=True)
    moment = datetime.combine(day, at_time, tzinfo=tz)
    if moment <= local_now:
        raise TimeParseError("That time has already passed.")
    return When(moment, all_day=False)
