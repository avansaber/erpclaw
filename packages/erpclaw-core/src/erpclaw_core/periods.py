"""Typed periods resolved by code, never by the model.

The model sends a kind; code works out the dates. Every resolution returns
from/to dates and a label that states them, so the owner always sees which
dates a figure covers.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date

from .common import Refusal


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    phrase: str

    @property
    def label(self) -> str:
        return f"{self.start:%d %b %Y} to {self.end:%d %b %Y}"


def _month_end(y: int, mth: int) -> date:
    return date(y, mth, calendar.monthrange(y, mth)[1])


def _add_months(y: int, mth: int, delta: int) -> tuple[int, int]:
    idx = y * 12 + (mth - 1) + delta
    return idx // 12, idx % 12 + 1


def fiscal_year_bounds(fy: int, start_month: int) -> tuple[date, date]:
    """FY N ends in calendar year N (FY 2025 with an April start runs Apr 2024 to Mar 2025)."""
    if not 1 <= fy <= 9999:
        raise Refusal(f"The year {fy} is outside 1 to 9999.", "bad_period")
    if start_month != 1 and not 1 <= fy - 1 <= 9999:
        raise Refusal(f"The year {fy - 1} is outside 1 to 9999.", "bad_period")
    if start_month == 1:
        return date(fy, 1, 1), date(fy, 12, 31)
    sy, sm = fy - 1, start_month
    ey, em = _add_months(sy, sm, 11)
    return date(sy, sm, 1), _month_end(ey, em)


def fiscal_year_of(d: date, start_month: int) -> int:
    if start_month == 1:
        return d.year
    return d.year + 1 if d.month >= start_month else d.year


def period_for(kind: str, today: date, fy_start_month: int, year: int | None = None,
               start: date | None = None, end: date | None = None) -> Period:
    """The dates a typed period covers: `this_month`, `last_month`, `year` (with the financial year number) or
    `from_to` (with the start and end dates)."""
    if kind == "this_month":
        return Period(date(today.year, today.month, 1), today, "this month")
    if kind == "last_month":
        y, mth = _add_months(today.year, today.month, -1)
        return Period(date(y, mth, 1), _month_end(y, mth), "last month")
    if kind == "year":
        if year is None:
            raise Refusal("A year period needs the financial year number.", "bad_period")
        return Period(*fiscal_year_bounds(year, fy_start_month), f"FY {year}")
    if kind == "from_to":
        if start is None or end is None:
            raise Refusal("A from_to period needs a start and an end date.", "bad_period")
        if end < start:
            raise Refusal("The end date is before the start date.", "bad_period")
        return Period(start, end, f"{start} to {end}")
    raise Refusal(f"I can't tell which dates '{kind}' means.", "bad_period")
