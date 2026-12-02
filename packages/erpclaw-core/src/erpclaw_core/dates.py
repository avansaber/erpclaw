"""Calendar days of Unix moments in the company's time zone.

A provider stamps its lines in Unix time; the books date them by the
company's calendar day, never the machine's. Bank feeds need the same
rule as payments but may not import payments, so it lives here.
"""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from .common import Ctx


def day_of_timestamp(ctx: Ctx, unix_seconds: int | float) -> date:
    """The company's calendar day of the Unix moment `unix_seconds`: the
    moment in the company's time zone (`ctx.extra["time_zone"]`, UTC when
    the context carries none), as a date. A pinned test today does not move
    a fixed moment."""
    zone = (ctx.extra or {}).get("time_zone") or "UTC"
    return datetime.fromtimestamp(unix_seconds, ZoneInfo(zone)).date()
