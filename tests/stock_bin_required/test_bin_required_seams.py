"""The goods-in pair takes a bin. A receipt line puts its goods away into the bin it names, and a line with none
leaves them unassigned; a return out of a warehouse whose bins hold the item names the bin its goods leave, unless
the stock outside bins covers it. The bin's quantity follows the entry in the caller's own commit. A caller that does not declare the bin move among its
uses cannot put goods away: its card does not commit and nothing is saved.

The worked example: 100 widgets at 12.00 in Main Warehouse, 60 of them in bin A-01.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

import binned_consumer as consumer
from rule_books import DAY, approved, binned, card, contract, fresh, lines, not_committed, places, put
from service_plugins import install  # tests/ is on the path

from erpclaw_core import approvals
from erpclaw_core.common import Refusal

D = Decimal


@pytest.fixture
def b(engine):
    books = fresh(engine)
    binned(books, "A-01")
    put(books, "Widget", "60", "A-01")
    return books


def _line(b, qty: str, **extra) -> dict:
    return {"item": b.ids["Widget"], "warehouse": b.ids["Main Warehouse"], "qty": qty, "rate": "12.00", **extra}


def _receive(b, voucher: str, *lines: dict):
    return approved(b, "receive_binned_goods", voucher=voucher, posting_date=DAY.isoformat(), lines=list(lines))


def _refused(b, name: str, fields: dict) -> Refusal:
    with pytest.raises(Refusal) as caught:
        approvals.propose(b.engine, contract(name), fields, company_id=b.company)
    return caught.value


def test_a_receipt_line_puts_its_goods_away_and_one_without_a_bin_stays_unassigned(b, engine, monkeypatch):
    install(monkeypatch, engine, consumer.plugin())
    shown = card(b, "receive_binned_goods", voucher="rc-1", posting_date=DAY.isoformat(),
                 lines=[_line(b, "10", bin="A-01"), _line(b, "4")])
    assert lines(shown, "Widget @ A-01") == [["Widget @ A-01", "10 put away into bin A-01, 70 unit there after"]]
    _, out = _receive(b, "rc-1", _line(b, "10", bin="A-01"), _line(b, "4"))
    assert out.data["out"]["lines"][0]["card_rows"] == [
        {"label": "Widget @ A-01", "value": "10 put away into bin A-01, 70 unit there after",
         "figures": [{"text": "70", "kind": "quantity"}]}]
    assert "card_rows" not in out.data["out"]["lines"][1]
    assert b.head("Widget", "Main Warehouse") == (D("114"), D("1368.00"))
    assert places(b, "Widget") == {"A-01": D("70"), "unassigned": D("44")}
    b.verify()


def test_a_return_out_names_the_bin_its_goods_leave(b, engine, monkeypatch):
    install(monkeypatch, engine, consumer.plugin())
    _receive(b, "rc-2", _line(b, "10"))  # no bin of its own, so a return with no bin takes the stock outside bins
    put(b, "Widget", "50", "A-01")  # nothing outside a bin, so a return with no bin has nothing to take
    back = {"voucher": "sb-1", "posting_date": DAY.isoformat(), "original_voucher": "rc-2", "original_line": 1,
            "qty": "3"}
    no = _refused(b, "send_binned_goods_back", back)
    assert (no.code, no.data["field"], no.data["bins"]) == ("bin_required", "bin", ["A-01"])
    shown, out = approved(b, "send_binned_goods_back", **back, bin="A-01")
    assert lines(shown, "Widget @ A-01") == [["Widget @ A-01", "3 out of bin A-01, 107 unit there after"]]
    assert out.data["out"]["cost"] == "36.00"
    assert b.head("Widget", "Main Warehouse") == (D("107"), D("1284.00"))
    assert places(b, "Widget") == {"A-01": D("107"), "unassigned": D("0")}
    b.verify()


def test_an_unknown_bin_names_its_line(b, engine, monkeypatch):
    install(monkeypatch, engine, consumer.plugin())
    no = _refused(b, "receive_binned_goods", {"voucher": "rc-3", "posting_date": DAY.isoformat(),
                                              "lines": [_line(b, "1"), _line(b, "2", bin="Z-9")]})
    assert no.code == "bin_unknown"
    assert (no.data["field"], no.data["line"]) == ("bin", 2)
    assert no.options == ["A-01"]


def test_a_caller_that_does_not_declare_the_bin_move_saves_nothing(b, engine, monkeypatch):
    install(monkeypatch, engine, consumer.plugin(bins=False))
    shown = card(b, "receive_binned_goods", voucher="rc-4", posting_date=DAY.isoformat(),
                 lines=[_line(b, "10", bin="A-01")])
    out = not_committed(b, shown)
    assert out.status == "refused"
    assert b.head("Widget", "Main Warehouse") == (D("100"), D("1200.00"))
    assert places(b, "Widget") == {"A-01": D("60"), "unassigned": D("40")}
