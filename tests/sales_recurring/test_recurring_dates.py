"""The anchored run dates (Odoo, no drift). Pure: no database."""
from datetime import date

from erpclaw_sales.recurring import run_date


def test_monthly_from_31_jan():
    start = date(2026, 1, 31)
    assert [run_date(start, "month", 1, k) for k in range(5)] == [
        date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31),
        date(2026, 4, 30), date(2026, 5, 31)]


def test_monthly_from_31_jan_leap():
    start = date(2028, 1, 31)
    assert [run_date(start, "month", 1, k) for k in range(3)] == [
        date(2028, 1, 31), date(2028, 2, 29), date(2028, 3, 31)]


def test_month_end_option_from_30_apr():
    start = date(2026, 4, 30)
    assert [run_date(start, "month", 1, k, True) for k in range(3)] == [
        date(2026, 4, 30), date(2026, 5, 31), date(2026, 6, 30)]


def test_every_two_weeks_from_monday():
    start = date(2026, 12, 1)  # a Monday in the test calendar
    assert [run_date(start, "week", 2, k) for k in range(3)] == [
        date(2026, 12, 1), date(2026, 12, 15), date(2026, 12, 29)]


def test_yearly_from_29_feb():
    start = date(2028, 2, 29)
    assert [run_date(start, "year", 1, k) for k in range(5)] == [
        date(2028, 2, 29), date(2029, 2, 28), date(2030, 2, 28),
        date(2031, 2, 28), date(2032, 2, 29)]


def test_daily_interval():
    start = date(2026, 12, 1)
    assert [run_date(start, "day", 3, k) for k in range(3)] == [
        date(2026, 12, 1), date(2026, 12, 4), date(2026, 12, 7)]
