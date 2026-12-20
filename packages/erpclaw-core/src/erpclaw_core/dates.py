"""Calendar days: of Unix moments in the company's time zone, and as a card shows them.

A provider stamps its lines in Unix time; the books date them by the
company's calendar day, never the machine's. Bank feeds need the same
rule as payments but may not import payments, so it lives here. A card
shows a day one way, "5 Jan 2026", wherever it is built.
"""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from .common import Ctx

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def day_of_timestamp(ctx: Ctx, unix_seconds: int | float) -> date:
    """The company's calendar day of the Unix moment `unix_seconds`: the
    moment in the company's time zone (`ctx.extra["time_zone"]`, UTC when
    the context carries none), as a date. A pinned test today does not move
    a fixed moment."""
    zone = (ctx.extra or {}).get("time_zone") or "UTC"
    return datetime.fromtimestamp(unix_seconds, ZoneInfo(zone)).date()


def display_day(value: date | str) -> str:
    """A day as a card shows it: the day with no leading zero, the short month name and the year ("5 Jan 2026").
    Takes a date or its ISO text; other text fails in `date.fromisoformat`, as the parse of the caller would."""
    day = date.fromisoformat(value) if isinstance(value, str) else value
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"
