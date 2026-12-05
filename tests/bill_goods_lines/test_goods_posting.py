"""Goods posting legs, card rows and the submit recheck, with no database.

Picks are built by the real resolve code on synthetic books, or made
directly; accounts come from a patched role lookup.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from erpclaw_core import ledger, masters
from erpclaw_core.common import Refusal
from erpclaw_core.contracts import Shown
from erpclaw_purchases import bill_goods
from erpclaw_purchases import match as matchbox
from erpclaw_purchases.bill_goods import PickedLine

from test_goods_pick import FakeBooks

D = Decimal
ITEM = "Copper Widget"
SUPPLIER = {"id": "supplier-1", "name": "Harbor Metals"}
ACCOUNTS = {
    "stock_received_not_billed": {"id": "acct-2300", "number": "2300",
                                  "name": "Stock Received Not Billed"},
    "purchase_price_variance": {"id": "acct-5220", "number": "5220",
                                "name": "Purchase Price Variance"},
}


class _RowResult:
    def __init__(self, row):
        self.row = row

    def mappings(self):
        return self

    def first(self):
        return self.row


class _OneAccountConn:
    def __init__(self, row):
        self.row = row

    def execute(self, *args, **kwargs):
        return _RowResult(self.row)


@pytest.fixture
def books(monkeypatch):
    from decimal import ROUND_HALF_UP
    fake = FakeBooks()
    ctx = SimpleNamespace(company_id="co", company_name="Co", currency="USD",
                          today=date(2026, 11, 15),
                          conn=_OneAccountConn({"id": "acct-6200", "number": "6200",
                                                "name": "Electricity"}))

    def _fake_net_rate(order_line):
        qty = D(order_line.get("quantity") or 0)
        if qty <= 0:
            raise AssertionError("order line has no quantity")
        return (D(order_line.get("amount") or 0) / qty).quantize(
            D("0.0001"), rounding=ROUND_HALF_UP)

    def _fake_totals(ctx, receipt_line_id):
        line = fake.receipt_lines[receipt_line_id]
        accepted = D(line.get("accepted") or 0)
        returned = D(line.get("returned") or 0)
        billed = D(fake.billed_receipt.get(receipt_line_id, D("0")))
        rest = accepted - returned - billed
        value = D(line.get("value") or 0)
        if accepted > 0:
            rate = (value / accepted).quantize(D("0.0001"), rounding=ROUND_HALF_UP)
        else:
            order_line = fake.order_lines[line["order_line_id"]]
            rate = _fake_net_rate(order_line)
        return {"accepted": accepted, "returned": returned, "billed": billed,
                "rest": rest, "rate": rate, "value": value}

    monkeypatch.setattr(bill_goods, "net_rate", _fake_net_rate)
    monkeypatch.setattr(bill_goods, "receipt_line_totals", _fake_totals)
    monkeypatch.setattr(masters, "find_item",
                        lambda ctx, said: {"id": f"item-{said}", "name": said, "kind": "stock"})
    monkeypatch.setattr(bill_goods, "open_order_lines",
                        lambda ctx, supplier_id, item_id: [
                            ln for ln in fake.order_lines.values()
                            if ln["item_id"] == item_id
                            and fake.orders[ln["order_number"]]["supplier_id"] == supplier_id
                            and fake.billed_order.get(ln["id"], D("0")) < ln["quantity"]])
    monkeypatch.setattr(bill_goods, "receipt_lines_of",
                        lambda ctx, order_line_id: sorted(
                            [dict(ln) for ln in fake.receipt_lines.values()
                             if ln["order_line_id"] == order_line_id],
                            key=lambda row: (str(row["receipt_number"]), row["line_no"])))
    monkeypatch.setattr(bill_goods, "billed_on_order_line",
                        lambda ctx, line_id: fake.billed_order.get(line_id, D("0")))
    monkeypatch.setattr(bill_goods, "billed_on_receipt_line",
                        lambda ctx, line_id: fake.billed_receipt.get(line_id, D("0")))
    monkeypatch.setattr(bill_goods, "cleared_on_receipt_line",
                        lambda ctx, line_id: fake.cleared_receipt.get(line_id, D("0")))
    monkeypatch.setattr(bill_goods, "is_service_order_line",
                        lambda ctx, line: bool(line.get("account_id")))
    monkeypatch.setattr(matchbox, "read_settings", lambda ctx: dict(fake.settings))
    monkeypatch.setattr(bill_goods, "_returns_value", lambda ctx, line, currency: D("0"))
    monkeypatch.setattr(ledger, "account_by_type", lambda ctx, role: dict(ACCOUNTS[role]))
    return fake, ctx


def _pick(**fields):
    base = {"line_no": 1, "item_id": "item-1", "item_name": ITEM, "quantity": D("6"),
            "rate": D("30.00"), "rate_sent": False, "amount": D("180.00"),
            "order_id": "order-1", "order_number": "PO-2026-00001",
            "order_line_id": "line-1", "order_line_no": 1, "ordered_qty": D("10"),
            "ordered_amount": D("300.00"), "service": False, "service_account_id": None,
            "receipt_id": "receipt-1", "receipt_number": "PRN-2026-00001",
            "receipt_line_id": "rline-1", "receipt_line_no": 1,
            "receipt_value": D("180.00"), "accepted": D("6"), "returned": D("0"),
            "verdict": "within the tolerance: billed 6 of 6 received"}
    base.update(fields)
    return PickedLine(**base)


def test_two_lines_share_one_receipt_line_cumulative_total(books):
    fake, ctx = books
    fake.order("PO-2026-00001")
    line = fake.order_line("PO-2026-00001", ITEM, "3", "10.00")
    fake.receipt("PRN-2026-00001", "PO-2026-00001")
    fake.receipt_line("PRN-2026-00001", line["id"], "3", "10.00")
    req = {"item": ITEM, "quantity": "1", "rate": "3.3333", "order": None,
           "receipt": None, "dimensions": None}
    picks, _pairs = bill_goods.resolve_all(
        ctx, SUPPLIER, [dict(req, line_no=1), dict(req, line_no=2)], "USD")
    assert bill_goods.clear_picks(ctx, picks, "USD") == [D("3.33"), D("3.34")]


def test_goods_posting_has_one_leg_for_each_account(books):
    _fake, ctx = books
    stock_even = _pick()
    stock_dear = _pick(line_no=2, quantity=D("11"), amount=D("330.00"),
                       tags=(("Department", "Sales"),))
    service = _pick(line_no=3, service=True, service_account_id="acct-6200",
                    quantity=D("2"), rate=D("60.00"), amount=D("120.00"),
                    receipt_id=None, receipt_number=None, receipt_line_id=None,
                    receipt_line_no=None, receipt_value=D("0"), accepted=D("0"))
    posting = bill_goods.goods_posting(
        ctx, [stock_even, stock_dear, service],
        [D("180.00"), D("300.00"), D("0.00")],
        [D("180.00"), D("330.00"), D("120.00")])
    by_account = [(leg.account_id, leg.debit, leg.credit, leg.dimensions) for leg in posting.legs]
    assert by_account == [
        ("acct-2300", D("480.00"), D("0"), None),
        ("acct-5220", D("30.00"), D("0"), {"Department": "Sales"}),
        ("acct-6200", D("120.00"), D("0"), None)]
    assert posting.books == [("Stock Received Not Billed", "2300", D("480.00")),
                             ("Purchase Price Variance", "5220", D("30.00")),
                             ("Electricity", "6200", D("120.00"))]
    assert posting.account_ids == {"acct-2300", "acct-5220", "acct-6200"}


def test_cheap_bill_posts_a_variance_credit_and_no_leg_when_even(books):
    _fake, ctx = books
    cheap = _pick(quantity=D("1"), rate=D("3.32"), amount=D("3.32"))
    posting = bill_goods.goods_posting(ctx, [cheap], [D("3.33")], [D("3.32")])
    variance = [leg for leg in posting.legs if leg.account_id == "acct-5220"]
    assert [(leg.debit, leg.credit) for leg in variance] == [(D("0"), D("0.01"))]
    even = bill_goods.goods_posting(ctx, [_pick()], [D("180.00")], [D("180.00")])
    assert [leg.account_id for leg in even.legs] == ["acct-2300"]
    assert even.books == [("Stock Received Not Billed", "2300", D("180.00"))]


def test_missing_variance_or_received_account_refuses(books, monkeypatch):
    _fake, ctx = books

    def missing_variance(ctx, role):
        if role == "purchase_price_variance":
            raise Refusal("Co has no purchase price variance account.",
                          "no_purchase_price_variance_account")
        return dict(ACCOUNTS[role])

    monkeypatch.setattr(ledger, "account_by_type", missing_variance)
    with pytest.raises(Refusal) as exc:
        bill_goods.goods_posting(ctx, [_pick()], [D("170.00")], [D("180.00")])
    assert exc.value.code == "no_purchase_price_variance_account"

    def missing_received(ctx, role):
        if role == "stock_received_not_billed":
            raise Refusal("Co has no stock received not billed account.",
                          "no_stock_received_not_billed_account")
        return dict(ACCOUNTS[role])

    monkeypatch.setattr(ledger, "account_by_type", missing_received)
    with pytest.raises(Refusal) as exc:
        bill_goods.goods_posting(ctx, [_pick()], [D("180.00")], [D("180.00")])
    assert exc.value.code == "no_stock_received_not_billed_account"


def test_goods_card_row_holds_rate_then_amount_only(books):
    _fake, _ctx = books
    sh = Shown("USD")
    bill_goods.goods_row(sh, _pick())
    card = sh.card().as_dict()
    assert card["lines"] == [[
        ITEM, ("30.00, 180.00 on PO-2026-00001 line 1, receipt PRN-2026-00001 line 1; "
               "within the tolerance: billed 6 of 6 received")]]
    assert [(entry["kind"], entry["value"]) for entry in card["amounts"]] == [
        ("unit_price", "30.00"), ("amount", "180.00")]


def test_recheck_fails_a_draft_pushed_out_after_it_was_saved(books, monkeypatch):
    fake, ctx = books
    fake.order("PO-2026-00001")
    line = fake.order_line("PO-2026-00001", ITEM, "10", "300.00")
    fake.receipt("PRN-2026-00001", "PO-2026-00001")
    rline = fake.receipt_line("PRN-2026-00001", line["id"], "6", "180.00")
    by_id = {line["id"]: dict(line, order_id=fake.orders["PO-2026-00001"]["id"]),
             fake.orders["PO-2026-00001"]["id"]: fake.orders["PO-2026-00001"],
             rline["id"]: dict(rline),
             fake.receipts["PRN-2026-00001"]["id"]: fake.receipts["PRN-2026-00001"],
             f"item-{ITEM}": {"id": f"item-{ITEM}", "name": ITEM}}
    monkeypatch.setattr(bill_goods, "_row_by_id",
                        lambda ctx, table, row_id: dict(by_id[row_id])
                        if row_id in by_id else None)
    stored = [{"line_no": 1, "item_id": f"item-{ITEM}", "order_line_id": line["id"],
               "receipt_line_id": rline["id"], "quantity": D("6"), "rate": D("30.00"),
               "dimension_set_id": None}]
    picks = bill_goods.recheck_all(ctx, stored, "USD")
    assert picks[0].verdict == "within the tolerance: billed 6 of 6 received"
    fake.billed_order[line["id"]] = D("4")
    with pytest.raises(Refusal) as exc:
        bill_goods.recheck_all(ctx, stored, "USD")
    assert exc.value.code == "bill_outside_tolerance"
    assert "billed 4; this bill 6, at most 6 may be billed" in exc.value.message
