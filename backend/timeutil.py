"""Time helpers. The whole system works in India Standard Time (fixed UTC+05:30).

Timestamps are stored as naive ISO strings in IST ('YYYY-MM-DD HH:MM:SS'), which keeps
the SQLite file readable and avoids any dependency on the computer's own time zone
(Windows has no built-in tz database, so zoneinfo would need an extra package).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from . import config

IST = timezone(timedelta(minutes=config.UTC_OFFSET_MINUTES))
SLOT = timedelta(minutes=config.SLOT_MINUTES)
FMT = "%Y-%m-%d %H:%M:%S"


def now_ist() -> datetime:
    """Current time in IST as a naive datetime."""
    return datetime.now(IST).replace(tzinfo=None)


def floor_slot(dt: datetime) -> datetime:
    minute = dt.minute - dt.minute % config.SLOT_MINUTES
    return dt.replace(minute=minute, second=0, microsecond=0)


def floor_hour(dt: datetime) -> datetime:
    return dt.replace(minute=0, second=0, microsecond=0)


def day_start(d: date | datetime) -> datetime:
    if isinstance(d, datetime):
        d = d.date()
    return datetime(d.year, d.month, d.day)


def month_start(d: date | datetime) -> datetime:
    return datetime(d.year, d.month, 1)


def next_month_start(d: date | datetime) -> datetime:
    if d.month == 12:
        return datetime(d.year + 1, 1, 1)
    return datetime(d.year, d.month + 1, 1)


def days_in_month(d: date | datetime) -> int:
    return (next_month_start(d) - month_start(d)).days


def fmt(dt: datetime) -> str:
    return dt.strftime(FMT)


def parse(s: str) -> datetime:
    return datetime.strptime(s[:19], FMT)


def hour_float(dt: datetime) -> float:
    return dt.hour + dt.minute / 60.0 + dt.second / 3600.0
