"""Working-hours slot generator and service argument parser."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Iterable
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class TimeSlot:
    start_dt: datetime
    end_dt: datetime
    start_iso: str
    end_iso: str
    label: str


def get_available_dates(now_dt: datetime, days_ahead: int) -> list[date]:
    """Return list of dates starting from today (inclusive) for days_ahead days."""
    if days_ahead < 1:
        return []
    start = now_dt.date()
    return [start + timedelta(days=offset) for offset in range(days_ahead)]


def day_bounds_iso(target_date: date, tz_name: str) -> tuple[str, str]:
    """Return UTC-offset-aware ISO boundaries for target_date in tz_name."""
    tz = ZoneInfo(tz_name)
    start_dt = datetime.combine(target_date, time(0, 0), tzinfo=tz)
    end_dt = start_dt + timedelta(days=1)
    return start_dt.isoformat(timespec="seconds"), end_dt.isoformat(timespec="seconds")


def generate_available_slots(
    *,
    target_date: date,
    duration_min: int,
    booked_intervals: Iterable[tuple[str, str]],
    work_start_hour: int,
    work_end_hour: int,
    slot_step_min: int,
    tz_name: str,
    now_dt: datetime | None = None,
) -> list[TimeSlot]:
    """Generate non-overlapping future slots fitting inside working hours."""
    if duration_min <= 0 or slot_step_min <= 0:
        return []
    if not (0 <= work_start_hour < work_end_hour <= 24):
        return []

    tz = ZoneInfo(tz_name)
    current_now = now_dt.astimezone(tz) if now_dt is not None else datetime.now(tz)

    day_start = datetime.combine(target_date, time(0, 0), tzinfo=tz) + timedelta(
        hours=work_start_hour
    )
    day_end = datetime.combine(target_date, time(0, 0), tzinfo=tz) + timedelta(
        hours=work_end_hour
    )

    parsed_booked: list[tuple[datetime, datetime]] = []
    for raw_start, raw_end in booked_intervals:
        b_start = datetime.fromisoformat(raw_start).astimezone(tz)
        b_end = datetime.fromisoformat(raw_end).astimezone(tz)
        parsed_booked.append((b_start, b_end))

    duration = timedelta(minutes=duration_min)
    step = timedelta(minutes=slot_step_min)
    slots: list[TimeSlot] = []

    cursor = day_start
    while cursor + duration <= day_end:
        slot_end = cursor + duration
        if cursor > current_now:
            overlaps = any(
                b_start < slot_end and b_end > cursor
                for b_start, b_end in parsed_booked
            )
            if not overlaps:
                slots.append(
                    TimeSlot(
                        start_dt=cursor,
                        end_dt=slot_end,
                        start_iso=cursor.isoformat(timespec="seconds"),
                        end_iso=slot_end.isoformat(timespec="seconds"),
                        label=cursor.strftime("%H:%M"),
                    )
                )
        cursor += step

    return slots


def parse_service_spec(raw_args: str) -> tuple[str, int, str]:
    """Parse '/add_service <name> | <duration_min> | <price>'."""
    parts = [p.strip() for p in raw_args.split("|")]
    if len(parts) != 3:
        raise ValueError("Format: /add_service <name> | <duration_min> | <price>")
    name, dur_str, price = parts
    if not name:
        raise ValueError("Service name cannot be empty.")
    try:
        duration_min = int(dur_str)
    except ValueError as exc:
        raise ValueError("Duration must be an integer number of minutes.") from exc
    if duration_min < 5 or duration_min > 720:
        raise ValueError("Duration must be between 5 and 720 minutes.")
    if not price:
        raise ValueError("Price label cannot be empty.")
    return name, duration_min, price
