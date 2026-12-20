"""`return_out` against a goods-received line, an internal receipt and a pair receipt, under both methods: part
returns cumulative, `receipt_cost` against `cost` (the moving-average cap, the FIFO group), each refusal, and the
reversal of its voucher with no cost of goods sold line. `verify_stock` agrees after each."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_stock import service as stock
from erpclaw_stock import tables as t

import goods_in_consumer as receiver
from service_plugins import install  # tests/ is on the path
from stock_fixtures import Books, consumer as stockuser
from test_goods_in_pair import DAY, case, entry_of, head_of, receive, verify
from conftest import file_books

from erpclaw_core.db import create_all
from erpclaw_core.setup import create_company



SUPPLIER = "Acme Parts"
FIRST = date(2026, 10, 1)


@pytest.fixture(params=["moving_average", "fifo"])
def books(engine, monkeypatch, request):
    engine = file_books(engine)
    create_all(engine)
    _case = case(name=f"return out {request.param}", method=request.param)
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    install(monkeypatch, engine, receiver.plugin(), stockuser())
    return Books(engine, _case)


@pytest.fixture
def mabooks(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = case(name="return out ma")
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    install(monkeypatch, engine, receiver.plugin(), stockuser())
    return Books(engine, _case)


@pytest.fixture
def fifobooks(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = case(name="return out fifo", method="fifo")
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    install(monkeypatch, engine, receiver.plugin(), stockuser())
    return Books(engine, _case)


def sendback(books, voucher, original_voucher, line, qty, when=DAY, **extra):
    """One send-back card through the planted consumer: propose, approve, and the stock service's output."""
    real = books.resolve({"voucher": voucher, "posting_date": when.isoformat(),
                          "original_voucher": original_voucher, "original_line": line, "qty": qty, **extra})
    card = approvals.propose(books.engine, REGISTRY.contracts["send_planted_goods_back"], real,
                             company_id=books.company)
    assert card.status == "card", card
    out = approvals.approve(books.engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    return out.data["out"]


def preview_sendback(books, voucher, original_voucher, line, qty, when=DAY):
    with books.engine.begin() as conn:
        return call_service(books.ctx(conn), receiver.NAME, "stock.preview_return_out", books.resolve(
            {"voucher_type": receiver.SENDBACK_TYPE, "voucher": voucher, "posting_date": when.isoformat(),
             "original": {"voucher": original_voucher, "line": line}, "qty": qty}))


def issue(books, voucher, qty, when):
    return books.call("issue", {"voucher_type": "sales_invoice", "voucher": voucher,
                                "posting_date": when.isoformat(), "lines": [
                                    {"item": "@item:wire", "warehouse": "@wh:main", "qty": qty}]}, write=True)


def add_supplier(books, name=SUPPLIER):
    card = approvals.propose(books.engine, REGISTRY.contracts["add_supplier"], {"name": name},
                             company_id=books.company)
    assert card.status == "card", card
    out = approvals.approve(books.engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)


def goods_receipt(books, qty, rate, when=FIRST, warehouse="Main Store"):
    card = approvals.propose(books.engine, REGISTRY.contracts["record_goods_received"], {
        "supplier": SUPPLIER, "date": when.isoformat(), "settlement": "still_owed", "warehouse": warehouse,
        "lines": [{"item": "Wire", "quantity": qty, "rate": rate}]}, company_id=books.company)
    assert card.status == "card", card
    out = approvals.approve(books.engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    return out.data


def reverse_voucher(books, voucher_type, voucher, when):
    return books.call("reverse_movements", {
        "original": {"voucher_type": voucher_type, "voucher": voucher}, "reversal_date": when.isoformat(),
        "reversal": {"voucher_type": f"{voucher_type}:reversal", "voucher": f"{voucher}-rev"}}, write=True)


def origin_voucher(books, kind):
    """A receipt of 10 at 2.00 of each kind, and the (voucher, line) a return out names for it."""
    if kind == "pair":
        receive(books, "rc-o", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "2.00"}],
                when=FIRST)
        return "rc-o", 1
    if kind == "internal":
        books.apply([{"op": "receive", "voucher": "@v:internal", "item": "@item:wire", "warehouse": "@wh:main",
                      "qty": "10", "rate": "2.00", "date": FIRST.isoformat()}])
        return books.sym("@v:internal"), 1
    add_supplier(books)
    data = goods_receipt(books, "10", "2.00")
    return data["voucher_id"], 1


@pytest.mark.parametrize("kind", ["pair", "internal", "gr"])
def test_return_out_against_each_origin(books, kind):
    voucher, line = origin_voucher(books, kind)
    seen = preview_sendback(books, "sb-1", voucher, line, "4")
    assert (seen["cost"], seen["receipt_cost"], seen["currency"]) == ("8.00", "8.00", "USD")
    assert seen["ledger_lines"] == [{"account": books.sym("@acct:inv"), "debit": "0.00", "credit": "8.00",
                                     "currency": "USD"}]  # the inventory credit only
    assert "card_rows" not in seen
    with books.engine.connect() as conn:
        original_id = conn.execute(select(t.entry.c.id).where(
            t.entry.c.company_id == books.company, t.entry.c.voucher_id == voucher,
            t.entry.c.line_no == line)).scalar_one()
        head_id = conn.execute(select(t.head.c.id).where(
            t.head.c.company_id == books.company)).scalar_one()
    assert seen["read_set"] == [["stock_head", head_id], ["stock_ledger_entry", original_id]]
    out = sendback(books, "sb-1", voucher, line, "4")
    assert (out["cost"], out["receipt_cost"]) == ("8.00", "8.00")
    row = entry_of(books, "sb-1")
    assert (row["direction"], row["qty"], row["value"], row["against_entry_id"], row["voucher_type"]) == \
        ("out", Decimal("4"), Decimal("8.00"), original_id, receiver.SENDBACK_TYPE)
    head = head_of(books, "@item:wire", "@wh:main")
    assert (head["qty"], head["value"]) == (Decimal("6"), Decimal("12.00"))
    verify(books)


def test_part_returns_are_cumulative(books):
    receive(books, "rc-p", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "2.00"}],
            when=FIRST)
    first = sendback(books, "sb-p1", "rc-p", 1, "4", when=date(2026, 10, 5))
    second = sendback(books, "sb-p2", "rc-p", 1, "3", when=date(2026, 10, 10))
    third = sendback(books, "sb-p3", "rc-p", 1, "3", when=date(2026, 10, 15))
    assert [r["receipt_cost"] for r in (first, second, third)] == ["8.00", "6.00", "6.00"]
    assert [r["cost"] for r in (first, second, third)] == ["8.00", "6.00", "6.00"]
    head = head_of(books, "@item:wire", "@wh:main")
    assert (head["qty"], head["value"]) == (Decimal("0"), Decimal("0.00"))
    verify(books)


def test_moving_average_caps_cost_at_pair_value(mabooks):
    books = mabooks
    receive(books, "rc-a", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "1.00"}],
            when=FIRST)
    receive(books, "rc-b", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "0.10"}],
            when=date(2026, 10, 2))
    issue(books, "@v:sale", "15", date(2026, 10, 5))  # 20 units at 11.00; 5 at 2.75 left
    capped = sendback(books, "sb-c1", "rc-a", 1, "4", when=date(2026, 10, 10))
    assert (capped["cost"], capped["receipt_cost"]) == ("2.75", "4.00")  # never more than the pair's value
    emptied = sendback(books, "sb-c2", "rc-a", 1, "1", when=date(2026, 10, 11))
    assert (emptied["cost"], emptied["receipt_cost"]) == ("0.00", "1.00")  # the pair's whole value left
    head = head_of(books, "@item:wire", "@wh:main")
    assert (head["qty"], head["value"]) == (Decimal("0"), Decimal("0.00"))
    verify(books)


def test_fifo_takes_from_own_receipt_first(fifobooks):
    books = fifobooks
    receive(books, "rc-a", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "1.00"}],
            when=FIRST)
    receive(books, "rc-b", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "3.00"}],
            when=date(2026, 10, 2))
    issue(books, "@v:sale", "6", date(2026, 10, 5))  # the oldest group first: 4 at 1.00 left of it
    out = sendback(books, "sb-f", "rc-b", 1, "8", when=date(2026, 10, 10))
    assert (out["cost"], out["receipt_cost"]) == ("24.00", "24.00")  # all eight from its own receipt
    verify(books)


def test_fifo_spills_to_oldest_groups(fifobooks):
    books = fifobooks
    receive(books, "rc-a", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "1.00"}],
            when=FIRST)
    receive(books, "rc-b", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "3.00"}],
            when=date(2026, 10, 2))
    issue(books, "@v:sale", "12", date(2026, 10, 5))  # its own receipt spent; 8 at 3.00 left
    out = sendback(books, "sb-s", "rc-a", 1, "4", when=date(2026, 10, 10))
    assert (out["cost"], out["receipt_cost"]) == ("12.00", "4.00")  # from the oldest group, pro-rata of its own
    again = sendback(books, "sb-s2", "rc-a", 1, "2", when=date(2026, 10, 11))
    assert (again["cost"], again["receipt_cost"]) == ("6.00", "2.00")  # the chain replays from quantities alone
    verify(books)


def test_return_out_writes_nothing_for_an_unknown_receipt(books):
    before = books.snapshot()
    with pytest.raises(Refusal) as caught:
        preview_sendback(books, "sb-x", "no-such-voucher", 1, "1")
    assert caught.value.code == "no_original_receipt"
    assert caught.value.data == {"voucher": "no-such-voucher", "line": 1}
    assert books.snapshot() == before


def test_return_out_against_an_issue_a_return_or_a_mirror_is_no_receipt(books):
    books.apply([{"op": "receive", "voucher": "@v:r", "item": "@item:wire", "warehouse": "@wh:main",
                  "qty": "10", "rate": "2.00", "date": FIRST.isoformat()}])
    books.apply([{"op": "issue", "voucher": "@v:s", "item": "@item:wire", "warehouse": "@wh:main",
                  "qty": "4", "date": DAY.isoformat(), "as": "sale1"}])
    books.apply([{"op": "return", "voucher": "@v:c", "against": "sale1", "qty": "1",
                  "date": DAY.isoformat()}])
    books.apply([{"op": "issue", "voucher": "@v:s2", "item": "@item:wire", "warehouse": "@wh:main",
                  "qty": "1", "date": date(2026, 10, 21).isoformat(), "as": "sale2"}])
    reverse_voucher(books, "sales_invoice", books.sym("@v:s2"), date(2026, 10, 25))
    before = books.snapshot()
    tried = [(books.sym("@v:s"), 1), (books.sym("@v:c"), 1),  # an issue, a return in
             (f"{books.sym('@v:s2')}-rev", 1), ("rc-never", 2)]  # a reversal's mirror, a missing line
    for voucher, line in tried:
        with pytest.raises(Refusal) as caught:
            preview_sendback(books, "sb-x", voucher, line, "1")
        assert caught.value.code == "no_original_receipt", voucher
    assert books.snapshot() == before  # reads write nothing


def test_return_out_against_opening_count_and_write_off_entries_is_no_receipt(books):
    from erpclaw_stock import count_stock, opening_stock, write_off

    card = approvals.propose(books.engine, REGISTRY.contracts[opening_stock.CONTRACT.name],
                             {"lines": [{"item": "Wire", "warehouse": "Main Store", "quantity": "5",
                                          "rate": "2.00"}]}, company_id=books.company)
    assert approvals.approve(books.engine, card.approval_id, card.digest).status == "committed"
    card = approvals.propose(books.engine, REGISTRY.contracts[write_off.CONTRACT.name],
                             {"item": "Wire", "warehouse": "Main Store", "quantity": "1",
                              "date": DAY.isoformat()}, company_id=books.company)
    assert approvals.approve(books.engine, card.approval_id, card.digest).status == "committed"
    card = approvals.propose(books.engine, REGISTRY.contracts[count_stock.CONTRACT.name],
                             {"date": DAY.isoformat(), "lines": [
                                 {"item": "Wire", "warehouse": "Main Store", "counted": "6"}]},
                             company_id=books.company)
    assert approvals.approve(books.engine, card.approval_id, card.digest).status == "committed"
    with books.engine.connect() as conn:
        rows = conn.execute(select(t.entry.c.voucher_id, t.entry.c.line_no).where(
            t.entry.c.company_id == books.company,
            t.entry.c.voucher_type.in_(("stock_opening", "stock_write_off", "stock_count")))).all()
    assert len(rows) == 3
    for voucher_id, line_no in rows:
        with pytest.raises(Refusal) as caught:
            preview_sendback(books, "sb-x", voucher_id, line_no, "1")
        assert caught.value.code == "no_original_receipt", voucher_id


def test_return_out_against_a_reversed_receipt_is_refused(books):
    receive(books, "rc-v", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "2.00"}],
            when=FIRST)
    reverse_voucher(books, receiver.RECEIPT_TYPE, "rc-v", DAY)
    before = books.snapshot()
    with pytest.raises(Refusal) as caught:
        preview_sendback(books, "sb-x", "rc-v", 1, "1")
    assert caught.value.code == "receipt_reversed"
    assert books.snapshot() == before


def test_return_out_above_the_receipt_less_its_returns_is_refused(books):
    receive(books, "rc-e", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "2.00"}],
            when=FIRST)
    sendback(books, "sb-e1", "rc-e", 1, "6", when=date(2026, 10, 5))
    before = books.snapshot()
    with pytest.raises(Refusal) as caught:
        preview_sendback(books, "sb-e2", "rc-e", 1, "5", when=date(2026, 10, 10))
    assert caught.value.code == "return_exceeds_receipt"
    assert caught.value.data == {"received": "10", "returned": "6"}
    assert books.snapshot() == before
    last = sendback(books, "sb-e2", "rc-e", 1, "4", when=date(2026, 10, 10))
    assert (last["cost"], last["receipt_cost"]) == ("8.00", "8.00")
    verify(books)


def test_return_out_above_what_is_on_hand_is_refused(books):
    receive(books, "rc-h", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "2.00"}],
            when=FIRST)
    issue(books, "@v:sale", "9", date(2026, 10, 5))
    before = books.snapshot()
    with pytest.raises(Refusal) as caught:
        preview_sendback(books, "sb-x", "rc-h", 1, "5")
    assert caught.value.code == "insufficient_stock"
    assert caught.value.data["on_hand"] == "1"
    assert books.snapshot() == before
    one = sendback(books, "sb-h", "rc-h", 1, "1")
    assert one["cost"] == "2.00"
    verify(books)


def test_reversal_of_a_sendback_carries_no_cost_of_goods_sold(books):
    receive(books, "rc-u", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "2.00"}],
            when=FIRST)
    sendback(books, "sb-u", "rc-u", 1, "4")
    out = reverse_voucher(books, receiver.SENDBACK_TYPE, "sb-u", date(2026, 10, 25))
    assert out["contribution"] == [{"account": books.sym("@acct:inv"), "net": "8.00", "currency": "USD"}]
    verify(books)


def test_gr_receipt_with_a_later_return_out_is_not_latest(books):
    from erpclaw_stock import reverse_goods_received

    add_supplier(books)
    data = goods_receipt(books, "10", "2.00")
    sendback(books, "sb-g", data["voucher_id"], 1, "2", when=date(2026, 10, 5))
    with pytest.raises(Refusal) as caught:
        approvals.propose(books.engine, REGISTRY.contracts[reverse_goods_received.NAME],
                          {"delivery": data["number"], "date": date(2026, 10, 10).isoformat()},
                          company_id=books.company)
    assert caught.value.code == "not_latest"
    verify(books)
