"""The goods-in pair through a real card: rows, heads, FIFO merge, two lines of one pair, numbering across two
calls, a line with no warehouse, the inventory lines only, the comparison refusing a posting that differs, and a
write service called outside a card. `verify_stock` agrees after each."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, new_id
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_stock import service as stock
from erpclaw_stock import tables as t

import goods_in_consumer as receiver
from service_plugins import install  # tests/ is on the path
from stock_fixtures import Books
from conftest import file_books

from erpclaw_core.db import create_all
from erpclaw_core.setup import create_company



DAY = date(2026, 10, 20)


def case(name="goods-in pair", currency="USD", method="moving_average", warehouses=None, items=None,
         default=None):
    books = {"currency": currency,
             "warehouses": warehouses or {"@wh:main": {"name": "Main Store", "account": "@acct:inv"}},
             "items": items or {"@item:wire": {"method": method}}}
    if default is not None:
        books["default_warehouse"] = default
    return {"name": name, "books": books, "before": []}


@pytest.fixture
def books(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = case()
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    install(monkeypatch, engine, receiver.plugin())
    return Books(engine, _case)


@pytest.fixture
def fifo_books(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = case(name="goods-in pair fifo", method="fifo")
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    install(monkeypatch, engine, receiver.plugin())
    return Books(engine, _case)


def receive(books, voucher, lines, when=DAY, **extra):
    """One receive card through the planted consumer: propose, approve, and the stock service's output."""
    real = books.resolve({"voucher": voucher, "posting_date": when.isoformat(), "lines": lines, **extra})
    card = approvals.propose(books.engine, REGISTRY.contracts["receive_planted_goods"], real,
                             company_id=books.company)
    assert card.status == "card", card
    out = approvals.approve(books.engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    return out.data["out"]


def preview(books, voucher, lines, when=DAY):
    with books.engine.begin() as conn:
        return call_service(books.ctx(conn), receiver.NAME, "stock.preview_receive", books.resolve(
            {"voucher_type": receiver.RECEIPT_TYPE, "voucher": voucher, "posting_date": when.isoformat(),
             "lines": lines}))


def verify(books):
    with books.engine.connect() as conn:
        ctx = books.ctx(conn)
        assert conn.execute(select(func.count()).select_from(t.entry).where(
            t.entry.c.company_id == books.company)).scalar() > 0  # an empty company is not a pass
        assert stock.verify_stock(ctx) == []


def entry_of(books, voucher, line_no=1):
    with books.engine.connect() as conn:
        return dict(conn.execute(select(t.entry).where(
            t.entry.c.company_id == books.company, t.entry.c.voucher_id == voucher,
            t.entry.c.line_no == line_no, t.entry.c.reverses_entry_id.is_(None))).mappings().one())


def head_of(books, item, warehouse):
    with books.engine.connect() as conn:
        return dict(conn.execute(select(t.head).where(
            t.head.c.company_id == books.company, t.head.c.item_id == books.sym(item),
            t.head.c.warehouse_id == books.sym(warehouse))).mappings().one())


def posting_lines(books, voucher):
    from erpclaw_core import ledger

    with books.engine.connect() as conn:
        ctx = books.ctx(conn)
        posting = ledger.posting_for_voucher(ctx, receiver.RECEIPT_TYPE, voucher)
        le = m.ledger_entry
        return [(r.account_id, r.debit, r.credit) for r in conn.execute(
            select(le.c.account_id, le.c.debit, le.c.credit).where(
                le.c.posting_id == posting["id"]).order_by(le.c.line_no)).mappings()]


def test_receive_writes_rows_heads_and_inventory_lines_only(books):
    before = preview(books, "rc-1", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10",
                                      "rate": "2.00"}])
    assert before["read_set"] == []  # a first receipt reads no head
    out = receive(books, "rc-1", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "2.00"}])
    assert out["lines"] == [{"warehouse": books.sym("@wh:main"), "name": "Main Store", "value": "20.00",
                             "currency": "USD", "entry_ids": out["entry_ids"]}]  # the line names its own entry
    assert "card_rows" not in out["lines"][0]  # left out when empty
    assert out["ledger_lines"] == [{"account": books.sym("@acct:inv"), "debit": "20.00", "credit": "0.00",
                                    "currency": "USD"}]  # the inventory debit only: no cost, no counter
    assert len(out["entry_ids"]) == 1
    row = entry_of(books, "rc-1")
    assert (row["direction"], row["qty"], row["value"], row["qty_after"], row["value_after"],
            row["voucher_type"], row["against_entry_id"], row["seq"]) == \
        ("in", Decimal("10"), Decimal("20.00"), Decimal("10"), Decimal("20.00"), receiver.RECEIPT_TYPE, None, 1)
    head = head_of(books, "@item:wire", "@wh:main")
    assert (head["qty"], head["value"], head["last_seq"], head["last_date"]) == \
        (Decimal("10"), Decimal("20.00"), 1, DAY)
    after = preview(books, "rc-2", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "1", "rate": "2.00"}])
    assert after["read_set"] == [["stock_head", head["id"]]]
    lines = posting_lines(books, "rc-1")
    assert len(lines) == 2  # the inventory debit and the owner's counter line
    assert sum(d for _, d, _ in lines) == sum(c for _, _, c in lines) == Decimal("20.00")
    verify(books)


def test_two_lines_of_one_pair_share_running_state(books):
    out = receive(books, "rc-2", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "2.00"},
                                  {"item": "@item:wire", "warehouse": "@wh:main", "qty": "5", "rate": "4.00"}])
    assert [line["value"] for line in out["lines"]] == ["20.00", "20.00"]
    assert out["ledger_lines"] == [{"account": books.sym("@acct:inv"), "debit": "40.00", "credit": "0.00",
                                    "currency": "USD"}]  # one debit for the inventory account
    first, second = entry_of(books, "rc-2", 1), entry_of(books, "rc-2", 2)
    assert (first["qty_after"], first["value_after"]) == (Decimal("10"), Decimal("20.00"))
    assert (second["qty_after"], second["value_after"]) == (Decimal("15"), Decimal("40.00"))
    head = head_of(books, "@item:wire", "@wh:main")
    assert (head["qty"], head["value"], head["last_seq"]) == (Decimal("15"), Decimal("40.00"), 2)
    verify(books)


def test_line_numbers_continue_across_two_calls(books):
    """Two service calls of one document (as grouped issues do): the second continues the numbering, and the
    owner's single posting carries the summed lines."""
    from erpclaw_core import ledger
    from erpclaw_stock.service import Trusted

    trusted = Trusted("two receive calls of one document in this test")
    with books.engine.begin() as conn:
        ctx = books.ctx(conn)
        item, wh = books.sym("@item:wire"), books.sym("@wh:main")
        stock.receive_in(ctx, receiver.RECEIPT_TYPE, "rc-3", DAY, [
            {"item": item, "warehouse": wh, "qty": "10", "rate": "2.00"},
            {"item": item, "warehouse": wh, "qty": "5", "rate": "4.00"}], trusted=trusted)
        stock.receive_in(ctx, receiver.RECEIPT_TYPE, "rc-3", DAY, [
            {"item": item, "warehouse": wh, "qty": "2", "rate": "1.00"}], trusted=trusted)
        counter = ledger.account_by_type(ctx, "stock_received_not_billed")["id"]
        ledger.post(ctx, DAY, receiver.RECEIPT_TYPE, "rc-3", [
            ledger.Line(books.sym("@acct:inv"), debit=Decimal("42.00")),
            ledger.Line(counter, credit=Decimal("42.00"))])
        trusted.verify(ctx)
    with books.engine.connect() as conn:
        numbers = [r for r in conn.execute(select(t.entry.c.line_no).where(
            t.entry.c.company_id == books.company, t.entry.c.voucher_id == "rc-3").order_by(
            t.entry.c.line_no)).scalars()]
    assert numbers == [1, 2, 3]
    head = head_of(books, "@item:wire", "@wh:main")
    assert (head["qty"], head["value"]) == (Decimal("17"), Decimal("42.00"))
    verify(books)


def test_fifo_receipts_at_one_rate_merge_across_calls(fifo_books):
    books = fifo_books
    receive(books, "rc-m1", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "2.00"}])
    receive(books, "rc-m2", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "5", "rate": "2.00"}])
    receive(books, "rc-m3", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "5", "rate": "3.00"}])
    with books.engine.connect() as conn:
        groups = {}
        for voucher in ("rc-m1", "rc-m2", "rc-m3"):
            entry_id = conn.execute(select(t.entry.c.id).where(
                t.entry.c.company_id == books.company, t.entry.c.voucher_id == voucher)).scalar_one()
            layer = conn.execute(select(t.layer).where(t.layer.c.entry_id == entry_id)).mappings().one()
            groups[voucher] = (layer["id"], layer["group_id"])
    assert groups["rc-m2"][1] == groups["rc-m1"][0]  # the same rate joins the open group
    assert groups["rc-m3"][1] == groups["rc-m3"][0]  # another rate opens its own group
    verify(books)


def test_line_without_warehouse_uses_company_default(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = case(name="goods-in default", default="@wh:main", warehouses={
        "@wh:main": {"name": "Main Store", "account": "@acct:inv"},
        "@wh:back": {"name": "Back Store", "account": "@acct:inv"}})
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    install(monkeypatch, engine, receiver.plugin())
    books = Books(engine, _case)
    out = receive(books, "rc-d", [{"item": "@item:wire", "qty": "10", "rate": "2.00"}])
    assert out["lines"][0]["warehouse"] == books.sym("@wh:main")
    assert out["lines"][0]["name"] == "Main Store"
    assert head_of(books, "@item:wire", "@wh:main")["qty"] == Decimal("10")
    verify(books)


def test_line_without_warehouse_uses_item_default(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = case(name="goods-in item default", warehouses={
        "@wh:main": {"name": "Main Store", "account": "@acct:inv"},
        "@wh:back": {"name": "Back Store", "account": "@acct:inv"}})
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    install(monkeypatch, engine, receiver.plugin())
    books = Books(engine, _case)
    with books.engine.begin() as conn:  # a second stock item whose default is the back store
        ctx = books.ctx(conn)
        bolt = new_id()
        conn.execute(m.item.insert().values(id=bolt, company_id=books.company, name="Bolt", unit="unit",
                                            standard_rate="1"))
        stock.make_stock_item(ctx, bolt, "moving_average", default_warehouse=books.sym("@wh:back"))
    out = receive(books, "rc-i", [{"item": bolt, "qty": "10", "rate": "2.00"}])
    assert out["lines"][0]["warehouse"] == books.sym("@wh:back")
    verify(books)


def test_line_without_warehouse_asks_when_ambiguous(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = case(name="goods-in ambiguous", warehouses={
        "@wh:main": {"name": "Main Store", "account": "@acct:inv"},
        "@wh:back": {"name": "Back Store", "account": "@acct:inv"}})
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    install(monkeypatch, engine, receiver.plugin())
    books = Books(engine, _case)
    before = books.snapshot()
    with pytest.raises(Refusal) as caught:
        preview(books, "rc-a", [{"item": "@item:wire", "qty": "10", "rate": "2.00"}])
    assert caught.value.code == "warehouse_ambiguous"
    assert books.snapshot() == before  # nothing written
    named = receive(books, "rc-a", [{"item": "@item:wire", "warehouse": "@wh:back", "qty": "10", "rate": "2.00"}])
    assert named["lines"][0]["warehouse"] == books.sym("@wh:back")
    verify(books)


@pytest.mark.parametrize("tamper", ["drop_inventory", "off_by_cent"])
def test_a_posting_that_differs_from_the_stock_lines_refuses_the_whole_commit(engine, monkeypatch, tamper):
    engine = file_books(engine)
    create_all(engine)
    _case = case(name="goods-in tamper", warehouses={
        "@wh:main": {"name": "Main Store", "account": "@acct:inv"},
        "@wh:raw": {"name": "Raw Store", "account": "@acct:inv_raw"}})
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    install(monkeypatch, engine, receiver.plugin())
    books = Books(engine, _case)
    lines = [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "10", "rate": "2.00"},
             {"item": "@item:wire", "warehouse": "@wh:raw", "qty": "5", "rate": "4.00"}]
    before = books.snapshot()
    real = books.resolve({"voucher": "rc-t", "posting_date": DAY.isoformat(), "lines": lines, "tamper": tamper})
    card = approvals.propose(books.engine, REGISTRY.contracts["receive_planted_goods"], real,
                             company_id=books.company)
    out = approvals.approve(books.engine, card.approval_id, card.digest)
    assert out.status == "refused" and out.data.get("code") == "stock_posting_mismatch", (out.status, out.text)
    assert books.snapshot() == before  # the stock rows and the posting rolled back together
    good = receive(books, "rc-t", lines)
    assert [line["value"] for line in good["lines"]] == ["20.00", "20.00"]
    assert len(good["ledger_lines"]) == 2  # one debit for each inventory account
    verify(books)


def test_write_service_outside_a_card_is_refused(books):
    before = books.snapshot()
    with books.engine.begin() as conn:
        ctx = books.ctx(conn)
        with pytest.raises(Refusal) as caught:
            stock.receive_in(ctx, receiver.RECEIPT_TYPE, "rc-x", DAY, [{
                "item": books.sym("@item:wire"), "warehouse": books.sym("@wh:main"), "qty": "1", "rate": "1.00"}])
        assert caught.value.code == "not_approved"
        conn.rollback()
    assert books.snapshot() == before


def test_receipt_below_minor_unit_and_bad_figures_are_refused(books):
    before = books.snapshot()
    with pytest.raises(Refusal) as caught:
        preview(books, "rc-z", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "1", "rate": "0.001"}])
    assert caught.value.code == "receipt_below_minor_unit"
    with pytest.raises(Refusal) as caught:
        preview(books, "rc-z", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "0", "rate": "2.00"}])
    assert caught.value.code == "bad_quantity"
    assert books.snapshot() == before
