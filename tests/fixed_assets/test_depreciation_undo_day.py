"""The day of the undo of a month of depreciation, and the day of the line that replaces it.

Two vans, 3,600.00 and 7,200.00 over 36 months from 1 Oct 2026: 300.00 a month together."""
from decimal import Decimal

import pytest

from erpclaw_core import door
from test_asset_register import CATEGORY, LINE, books, enable, refusal, us_books  # noqa: F401

VANS = dict(CATEGORY, name="Vans")


def van(book, name, amount):
    bill = book.play("record_bill", supplier="Elm", date="2026-10-01",
                     lines=[dict(LINE, amount=amount)])["data"]["number"]
    return book.play("add_asset", category="Vans", name=name, source_document=bill,
                     in_use_date="2026-10-01")["data"]["number"]


@pytest.fixture
def vans(books, monkeypatch):
    """Van 1 and van 2, January posted on 10 Feb 2027."""
    enable(books)
    books.play("add_account", number="4230", name="Gain on disposal", parent="4000")
    books.play("add_asset_category", **dict(VANS, gain_loss_account="4230"))
    first, second = van(books, "Van 1", "3600.00"), van(books, "Van 2", "7200.00")
    books.play("make_depreciation_schedule")
    monkeypatch.setenv("ERPCLAW_TODAY", "2027-02-10")
    books.play("post_depreciation", through="2027-01-31")
    return first, second


def cost_of(book, year):
    period = dict(kind="from_to", start=f"{year}-01-01", end=f"{year}-12-31")
    rows = book.read("get_report", report="profit_and_loss", period=period)["rows"]
    return sum((Decimal(r["amount"]) for r in rows if r["number"] == "6500"), Decimal(0))


def rows_of(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def test_the_undo_of_an_open_month_takes_the_day_of_that_month(books, vans):
    first, _ = vans
    assert (cost_of(books, 2026), cost_of(books, 2027)) == (Decimal("900.00"), Decimal("300.00"))
    card = books.card("reverse_depreciation", asset=first, month="2026-12")
    rows = rows_of(card)
    assert rows["Reversal date"] == "2026-12-31"
    assert rows["Schedule"] == "A replacement line will be due on 2026-12-31."
    assert [f["text"] for f in card["filled_in"]] == [
        "2026-12-31: you did not send reversal_date, so the reversal takes the day of the line it takes back."]
    books.approve(card)
    books.play("post_depreciation", through="2027-01-31")
    assert (cost_of(books, 2026), cost_of(books, 2027)) == (Decimal("900.00"), Decimal("300.00"))


def test_an_undo_dated_in_the_next_year_moves_the_new_line_to_that_day(books, vans):
    first, _ = vans
    card = books.card("reverse_depreciation", asset=first, month="2026-12", reversal_date="2027-02-10")
    rows = rows_of(card)
    assert rows["Reversal date"] == "2027-02-10"
    assert rows["Schedule"] == ("The reversal date 2027-02-10 is in another fiscal year than 2026-12-31, so the "
                                "replacement line will be due on 2027-02-10, the day of the reversal: both fall in "
                                "the same year.")
    books.approve(card)
    books.play("post_depreciation", through="2027-02-10")
    assert (cost_of(books, 2026), cost_of(books, 2027)) == (Decimal("900.00"), Decimal("300.00"))
    # in the same year a named day keeps the line on its own day
    card = books.card("reverse_depreciation", asset=first, month="2027-01", reversal_date="2027-02-10")
    assert rows_of(card)["Schedule"] == "A replacement line will be due on 2027-01-31."


def test_the_undo_of_a_locked_month_and_its_new_line_take_today(books, vans, monkeypatch):
    first, second = vans
    books.play("lock_periods", through="2026-12-31")
    card = books.card("reverse_depreciation", asset=first, month="2026-12")
    rows = rows_of(card)
    assert rows["Asset"] == f"{first} Dec 2026"
    assert rows["Reversal date"] == "2027-02-10"
    assert rows["Schedule"] == ("The period containing 2026-12-31 is locked, so the replacement line will be due on "
                                "2027-02-10, the day of the reversal: both fall in the same year.")
    assert [f["text"] for f in card["filled_in"]] == [
        "2027-02-10: you did not send reversal_date, and the period containing 2026-12-31 is locked, "
        "so today is used."]
    books.approve(card)
    assert (cost_of(books, 2026), cost_of(books, 2027)) == (Decimal("900.00"), Decimal("200.00"))

    monkeypatch.setenv("ERPCLAW_TODAY", "2027-03-01")
    saved = books.play("post_depreciation", through="2027-02-28")["data"]
    assert (saved["count"], saved["total"]) == (3, "400.00")
    assert (cost_of(books, 2026), cost_of(books, 2027)) == (Decimal("900.00"), Decimal("600.00"))
    history = books.read("list_depreciation", asset=first)
    moved, = [r for r in history["schedule"] if r["date"] == "2027-02-10"]
    assert (moved["status"], moved["label"]) == ("posted", f"{first} Dec 2026")

    books.play("dispose_asset", asset=first, disposal_date="2027-03-01", kind="scrap")
    books.play("dispose_asset", asset=second, disposal_date="2027-03-01", kind="sell", proceeds_account="1100",
               proceeds_amount="5000.00", gain_loss_account="4230")
    assert cost_of(books, 2026) == Decimal("900.00")


def test_a_sale_after_the_undo_of_a_locked_month_posts_its_new_line(books, vans, monkeypatch):
    first, _ = vans
    books.play("lock_periods", through="2026-12-31")
    books.play("reverse_depreciation", asset=first, month="2026-12")
    monkeypatch.setenv("ERPCLAW_TODAY", "2027-02-15")
    saved = books.play("dispose_asset", asset=first, disposal_date="2027-02-15", kind="sell",
                       proceeds_account="1100", proceeds_amount="2000.00", gain_loss_account="4230")["data"]
    # October to January less the December undone, the December line again, and 15 days of February
    assert saved["accumulated"] == "453.57"
    assert (cost_of(books, 2026), cost_of(books, 2027)) == (Decimal("900.00"), Decimal("353.57"))


def test_undo_then_the_same_month_again_keeps_both_years(books, vans, monkeypatch):
    """The replacement of an open month, and the line moved out of a locked month, each undone and posted again."""
    first, _ = vans
    for _ in range(2):
        books.play("reverse_depreciation", asset=first, month="2026-12")
        books.play("post_depreciation", through="2027-01-31")
        assert (cost_of(books, 2026), cost_of(books, 2027)) == (Decimal("900.00"), Decimal("300.00"))
    books.play("lock_periods", through="2026-12-31")
    books.play("reverse_depreciation", asset=first, month="2026-12")
    books.play("post_depreciation", through="2027-02-10")
    assert (cost_of(books, 2026), cost_of(books, 2027)) == (Decimal("900.00"), Decimal("300.00"))
    card = books.card("reverse_depreciation", asset=first, month="2026-12")
    assert rows_of(card)["Reversal date"] == "2027-02-10"
    assert rows_of(card)["Schedule"] == "A replacement line will be due on 2027-02-10."
    books.approve(card)
    books.play("post_depreciation", through="2027-02-10")
    assert (cost_of(books, 2026), cost_of(books, 2027)) == (Decimal("900.00"), Decimal("300.00"))


def test_a_day_that_holds_a_line_of_the_asset_is_refused(books, vans, monkeypatch):
    first, _ = vans
    books.play("lock_periods", through="2026-12-31")
    books.play("reverse_depreciation", asset=first, month="2026-12")
    text = refusal(books, "reverse_depreciation", "fa_line_day_taken", asset=first, month="2026-11")
    assert text == (f"{first} already has a depreciation line due on 2027-02-10 ({first} Dec 2026). "
                    "Give another reversal date, such as 2027-02-09.")
    books.play("reverse_depreciation", asset=first, month="2026-11", reversal_date="2027-02-09")
    monkeypatch.setenv("ERPCLAW_TODAY", "2027-02-28")
    text = refusal(books, "reverse_depreciation", "fa_line_day_taken", asset=first, month="2026-10")
    assert text == (f"{first} already has a depreciation line due on 2027-02-28 ({first} Feb 2027). "
                    "Give another reversal date, such as 2027-02-27.")
    saved = books.play("post_depreciation", asset=first, through="2027-02-28")["data"]
    assert (saved["count"], saved["total"]) == (3, "300.00")
    # van 1 only: January of both, less November and December of van 1 undone, then those two and its February
    assert (cost_of(books, 2026), cost_of(books, 2027)) == (Decimal("900.00"), Decimal("400.00"))


def test_a_disposal_dated_before_a_moved_line_is_refused(books, vans, monkeypatch):
    first, _ = vans
    books.play("lock_periods", through="2026-12-31")
    books.play("reverse_depreciation", asset=first, month="2026-12")
    for day in ("2027-02-05", "2027-02-10"):
        out = door.act(books.engine, "dispose_asset", dict(asset=first, disposal_date=day, kind="scrap"), books.owner)
        assert out.get("code") == "asset_disposal_before_depreciation", out
        assert out["text"] == (f"{first} has the depreciation of {first} Dec 2026 due on 2027-02-10. "
                               "Give a disposal date after 2027-02-10.")
    books.play("dispose_asset", asset=first, disposal_date="2027-02-11", kind="scrap")


def test_the_disposal_refusal_names_the_last_moved_line(books, vans):
    first, _ = vans
    books.play("lock_periods", through="2026-12-31")
    books.play("reverse_depreciation", asset=first, month="2026-12")
    books.play("reverse_depreciation", asset=first, month="2026-11", reversal_date="2027-02-09")
    out = door.act(books.engine, "dispose_asset", dict(asset=first, disposal_date="2027-02-09", kind="scrap"),
                   books.owner)
    assert (out.get("code"), out.get("text")) == ("asset_disposal_before_depreciation", (
        f"{first} has the depreciation of {first} Dec 2026 due on 2027-02-10. "
        "Give a disposal date after 2027-02-10.")), out
    books.play("dispose_asset", asset=first, disposal_date="2027-02-11", kind="scrap")


def test_a_part_month_never_shares_the_day_of_a_moved_line(books, vans):
    first, _ = vans
    books.play("lock_periods", through="2026-12-31")
    books.play("reverse_depreciation", asset=first, month="2026-12")
    books.play("post_depreciation", asset=first, through="2027-02-10")
    out = door.act(books.engine, "dispose_asset", dict(asset=first, disposal_date="2027-02-10", kind="scrap"),
                   books.owner)
    assert (out.get("code"), out.get("text")) == ("asset_disposal_before_depreciation", (
        f"{first} has the depreciation of {first} Dec 2026 posted on 2027-02-10. "
        "Give a disposal date after 2027-02-10.")), out
    saved = books.play("dispose_asset", asset=first, disposal_date="2027-02-14", kind="scrap")["data"]
    # October to January, the December line again, and 14 days of February
    assert saved["accumulated"] == "450.00"
