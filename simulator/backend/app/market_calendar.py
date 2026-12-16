"""Per-instrument market closure calendar for dataset gap validation.

The calendar is an explicit simulator validation policy, not broker-confirmed
trading hours. It lives in ``catalogue/closure_calendar.json`` so operators can
review and edit it before importing data for a date range.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

CALENDAR_PATH = Path(__file__).resolve().parent / "catalogue" / "closure_calendar.json"
WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


class MarketCalendarError(ValueError):
    """Raised when the closure calendar file is malformed."""


def _parse_utc(value: Any, label: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise MarketCalendarError(f"{label}: timestamp must be a non-empty string.")
    text = value.strip()
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise MarketCalendarError(f"{label}: invalid timestamp {text!r}.") from exc
    if parsed.tzinfo is None:
        raise MarketCalendarError(f"{label}: timestamp must include a timezone.")
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True)
class WeeklyClosure:
    name: str
    weekday: int
    start_time: time
    duration: timedelta

    def contains(self, gap_start: datetime, gap_end: datetime) -> bool:
        days_since_start = (gap_start.weekday() - self.weekday) % 7
        day = gap_start - timedelta(days=days_since_start)
        window_start = datetime(
            day.year, day.month, day.day, self.start_time.hour, self.start_time.minute,
            tzinfo=timezone.utc,
        )
        window_end = window_start + self.duration
        return window_start <= gap_start and gap_end <= window_end


@dataclass(frozen=True)
class HolidayClosure:
    name: str
    start: datetime
    end: datetime

    def contains(self, gap_start: datetime, gap_end: datetime) -> bool:
        return self.start <= gap_start and gap_end <= self.end


@dataclass(frozen=True)
class InstrumentCalendar:
    weekly_closures: tuple[WeeklyClosure, ...] = ()
    holiday_closures: tuple[HolidayClosure, ...] = ()

    def closes_gap(self, gap_start: datetime, gap_end: datetime) -> bool:
        """Return True when the whole gap lies inside one closure window."""
        if gap_end <= gap_start:
            return False
        return any(
            closure.contains(gap_start, gap_end)
            for closure in (*self.weekly_closures, *self.holiday_closures)
        )


def _parse_weekly(raw: Any, label: str) -> WeeklyClosure:
    if not isinstance(raw, dict):
        raise MarketCalendarError(f"{label}: weekly closure must be an object.")
    name = str(raw.get("name") or "").strip()
    weekday_name = str(raw.get("weekday") or "").strip().lower()
    if not name:
        raise MarketCalendarError(f"{label}: weekly closure needs a name.")
    if weekday_name not in WEEKDAYS:
        raise MarketCalendarError(f"{label}: unknown weekday {weekday_name!r}.")
    start_text = str(raw.get("start_time") or "").strip()
    try:
        start_time = time.fromisoformat(start_text)
    except ValueError as exc:
        raise MarketCalendarError(f"{label}: invalid start_time {start_text!r}.") from exc
    if start_time.tzinfo is not None:
        raise MarketCalendarError(f"{label}: start_time must be a plain UTC time.")
    duration_raw = raw.get("duration_hours")
    if not isinstance(duration_raw, (int, float)) or duration_raw <= 0:
        raise MarketCalendarError(f"{label}: duration_hours must be a positive number.")
    return WeeklyClosure(
        name=name,
        weekday=WEEKDAYS[weekday_name],
        start_time=start_time,
        duration=timedelta(hours=float(duration_raw)),
    )


def _parse_holiday(raw: Any, label: str) -> HolidayClosure:
    if not isinstance(raw, dict):
        raise MarketCalendarError(f"{label}: holiday closure must be an object.")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise MarketCalendarError(f"{label}: holiday closure needs a name.")
    start = _parse_utc(raw.get("start"), f"{label} start")
    end = _parse_utc(raw.get("end"), f"{label} end")
    if end <= start:
        raise MarketCalendarError(f"{label}: end must be after start.")
    return HolidayClosure(name=name, start=start, end=end)


@lru_cache
def load_calendar() -> dict[str, InstrumentCalendar]:
    try:
        data = json.loads(CALENDAR_PATH.read_text(encoding="utf-8"))
    except OSError as exc:
        raise MarketCalendarError(f"Cannot read closure calendar {CALENDAR_PATH}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise MarketCalendarError(f"Closure calendar is not valid JSON: {exc}") from exc
    instruments = data.get("instruments") if isinstance(data, dict) else None
    if not isinstance(instruments, dict):
        raise MarketCalendarError("Closure calendar must have an 'instruments' object.")
    calendars: dict[str, InstrumentCalendar] = {}
    for key, raw in instruments.items():
        label = f"Instrument {key!r}"
        if not isinstance(raw, dict):
            raise MarketCalendarError(f"{label}: calendar must be an object.")
        weekly_raw = raw.get("weekly_closures", [])
        holiday_raw = raw.get("holiday_closures", [])
        if not isinstance(weekly_raw, list) or not isinstance(holiday_raw, list):
            raise MarketCalendarError(f"{label}: closure lists must be arrays.")
        calendars[key.strip().lower()] = InstrumentCalendar(
            weekly_closures=tuple(
                _parse_weekly(item, f"{label} weekly closure {index + 1}")
                for index, item in enumerate(weekly_raw)
            ),
            holiday_closures=tuple(
                _parse_holiday(item, f"{label} holiday closure {index + 1}")
                for index, item in enumerate(holiday_raw)
            ),
        )
    return calendars


def get_instrument_calendar(instrument_key: str) -> InstrumentCalendar:
    """Return the calendar for an instrument. Unknown instruments have no closures."""
    return load_calendar().get(instrument_key.strip().lower(), InstrumentCalendar())
