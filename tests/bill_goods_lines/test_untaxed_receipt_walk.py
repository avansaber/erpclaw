"""A random walk of receipts, bills, returns, credits and cancels on one order line with a tax in its price.

Twelve fixed seeds, fifteen steps each. A bill claims the order's tax (the card's default), no tax, a lower tax or
a higher tax. Seeds 0 to 5 end with units billed without the tax, received, that bill cancelled and made again with
the default. Seeds 6 and 7 begin as books from before the tax was left out (receipts at the full price, bills
that do not fill the tax in by themselves), and are updated in the middle.

After every step: every posting balances; the stock account equals the stock value; the report of received not
billed equals its account; when every received unit is billed that account is 0.00; no receipt line made after the
update is above the order's untaxed price of its day; and on a line with no old receipt where every receipt line
came in at that price, the stock is its units at the untaxed price. When every received unit is billed on a line
with no old receipt and nothing returned or credited, or every receipt line at one unit value, price variance is
not lower than the real difference of the untaxed prices of the standing bills less their credits (no false
gain); and when every bill and credit also claims the order's tax, it is cents only.
Four more seeds walk with bills that all take the card's default, and must find all papers agreeing.
"""
from __future__ import annotations

from decimal import Decimal
import random

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_purchases import line_balance as lb
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import receipt_value
from erpclaw_purchases import tables as t

from test_goods_included_tax import RECEIVED, ROD, SUPPLIER, VARIANCE, Books

PRICES = ("11.00", "3.3333", "1.43")
CLAIMS = (None, None, [], ["INCL5"], ["INCL20"])
CENT = Decimal("0.01")


def _act(books, action, **fields) -> dict:
    out = door.act(books.engine, action, fields, books.owner)
    if out["kind"] == "card":
        out = door.approve(books.engine, out["card_id"], out["digest"], books.owner)
    assert out["kind"] in ("posted", "refusal"), out
    return out


def _figures(books) -> lb.Figures:
    with books.engine.connect() as conn:
        ctx = company_ctx(conn)
        line = conn.execute(select(ot.purchase_order_line.c.id)).scalar_one()
        return lb.figures(lb.read(ctx, [line])[line])


def _untaxed(amount: Decimal, rate: str) -> Decimal:
    return (amount / (1 + Decimal(rate) / 100)).quantize(CENT)


class Walk:
    def __init__(self, books, price: str):
        self.books, self.price = books, Decimal(price)
        self.old = False
        self.credited = False  # a credit was made: the check of no false gain then runs only on one unit value
        self.returned = False  # a return was made: the same
        self.documents = 0
        self.strict = 0  # steps where the false gain check ran
        self.held = 0  # steps where the stock was checked at the untaxed price
        self.agreed = 0  # steps where every paper agreed and price variance was cents only

    def check(self) -> None:
        books = self.books
        with books.engine.connect() as conn:
            ctx = company_ctx(conn)
            for posting in conn.execute(select(m.posting.c.id)).scalars():
                sides = conn.execute(select(m.ledger_entry.c.debit, m.ledger_entry.c.credit).where(
                    m.ledger_entry.c.posting_id == posting)).all()
                assert sum(Decimal(str(d)) for d, _ in sides) == sum(Decimal(str(c)) for _, c in sides)
            stock_accounts = list(conn.execute(select(m.account.c.name).where(
                m.account.c.company_id == ctx.company_id, m.account.c.account_type == "stock",
                m.account.c.is_group.is_(False))).scalars())
            receipt_rows = conn.execute(select(ot.purchase_receipt_line.c.accepted, ot.purchase_receipt_line.c.amount,
                                               ot.purchase_receipt_line.c.tax_left_out).join(
                ot.purchase_receipt, ot.purchase_receipt.c.id == ot.purchase_receipt_line.c.receipt_id).where(
                ot.purchase_receipt.c.status != "cancelled")).all()
            bill_rows = conn.execute(select(t.purchase_bill_line.c.bill_id, t.purchase_bill_line.c.line_no,
                                            t.purchase_bill_line.c.amount, t.purchase_bill_line.c.quantity).join(
                t.purchase_bill, t.purchase_bill.c.id == t.purchase_bill_line.c.bill_id).where(
                t.purchase_bill.c.status == "submitted")).all()
            credit_rows = conn.execute(select(ot.supplier_credit_line.c.credit_id, ot.supplier_credit_line.c.line_no,
                                              ot.supplier_credit_line.c.amount).join(
                ot.supplier_credit, ot.supplier_credit.c.id == ot.supplier_credit_line.c.credit_id).join(
                t.purchase_bill, t.purchase_bill.c.id == ot.supplier_credit.c.bill_id).where(
                t.purchase_bill.c.status == "submitted")).all()
        assert sum((books.balance(a) for a in stock_accounts), Decimal(0)) == books.on_hand()[1]
        out = door.act(books.engine, "get_report", {"report": "received_not_billed"}, books.owner)
        assert Decimal(out["data"]["total"]) == -books.balance(RECEIVED), out
        now = _figures(books)
        assert -books.balance(RECEIVED) == now.o
        if now.u == 0:
            assert books.balance(RECEIVED) == 0, now
        for accepted, amount, left in receipt_rows:  # no receipt above the order's untaxed price
            if left is not None and Decimal(str(accepted)) > 0:
                price = lb.price_of(Decimal(str(accepted)), self.price, "USD")
                assert Decimal(str(amount)) <= _untaxed(price, "10"), (accepted, amount)
        old = any(left is None for _, _, left in receipt_rows)
        tolerance = CENT * (self.documents + 2)
        normal = all(Decimal(str(amount)) == _untaxed(lb.price_of(Decimal(str(accepted)), self.price, "USD"), "10")
                     for accepted, amount, _ in receipt_rows)
        if not old and normal:  # every unit came in at the untaxed price, so stock holds them at it
            units, value = books.on_hand()
            assert abs(value - units * self.price / Decimal("1.1")) <= tolerance, (units, value)
            self.held += 1
        if now.u != 0 or old or not bill_rows:
            return
        values = {Decimal(str(amount)) / Decimal(str(accepted)) for accepted, amount, _ in receipt_rows
                  if Decimal(str(accepted)) > 0}
        if (self.returned or self.credited) and len(values) > 1:
            return
        bases = self._bases(bill_rows, credit_rows)
        real = sum((sign * (base - _untaxed(amount, "10")) for amount, base, sign in bases), Decimal(0))
        variance = books.balance(VARIANCE)
        assert variance >= real - tolerance, (variance, real)  # no false gain
        self.strict += 1
        if all(amount != base and _untaxed(amount, "10") == base for amount, base, _ in bases):
            assert abs(variance) <= tolerance, variance  # all papers agree: cents only
            self.agreed += 1

    def _bases(self, bill_rows, credit_rows) -> list[tuple[Decimal, Decimal, int]]:
        """Each standing bill line and each credit line on one: (its amount, that amount less the taxes in it, 1 for
        a bill and -1 for a credit)."""
        with self.books.engine.connect() as conn:
            ctx = company_ctx(conn)
            from erpclaw_core.plugins import call_service
            rows = call_service(ctx, "purchases", "tax.stored_lines_batch", {"vouchers": [
                {"voucher_type": "supplier_bill", "voucher_id": b} for b in sorted({r[0] for r in bill_rows})] + [
                {"voucher_type": "supplier_credit", "voucher_id": c} for c in sorted({r[0] for r in credit_rows})]})[
                "rows"]
        inside: dict = {}
        for row in rows:
            if row["kind"] == "tax" and row["price_included"]:
                key = (row["voucher_type"], row["voucher_id"], row["line_no"])
                inside[key] = inside.get(key, Decimal(0)) + Decimal(str(row["amount"]))
        return [(Decimal(str(a)), Decimal(str(a)) - inside.get(("supplier_bill", b, n), Decimal(0)), 1)
                for b, n, a, _ in bill_rows] + [
            (Decimal(str(a)), Decimal(str(a)) - inside.get(("supplier_credit", c, n), Decimal(0)), -1)
            for c, n, a in credit_rows]


#: Seeds whose walk ends with a bill without the tax cancelled and made again, and seeds updated in the middle.
REDONE = (0, 1, 2, 3, 4, 5)
UPDATED = (6, 7)


@pytest.mark.parametrize("seed", range(12))
def test_the_walk_keeps_stock_untaxed_and_shows_no_false_gain(books, monkeypatch, seed):
    seen = _walk(books, monkeypatch, seed)
    if seed in REDONE:
        assert seen["redone"] == 1
    if seed in UPDATED:
        assert seen["old receipts"] >= 1 and seen["new receipts"] >= 1, seen
    assert seen["strict"] >= STRICT[seed], seen
    if seed not in UPDATED:
        assert seen["held"] >= 1, seen


#: How many steps of each seed's walk run the check of no false gain, at least. Three seeds cannot run it: seeds 6
#: and 7 keep a receipt from before the update to the end, and seed 2 has every received unit billed only before its
#: first bill and at its end, where the last receipt came in below the untaxed price (earlier bills claimed INCL20)
#: after a return and a credit, so the line has two unit values.
STRICT = {0: 1, 1: 1, 2: 0, 3: 1, 4: 1, 5: 1, 6: 0, 7: 0, 8: 2, 9: 1, 10: 1, 11: 2}


@pytest.mark.parametrize("goods_first, variance", [(True, "-0.01"), (False, "0.01")], ids=["gain", "loss"])
def test_when_all_papers_agree_price_variance_is_cents_only(books, goods_first, variance):
    """7 x 1.4285 with 10% in the price: one unit is worth 1.30 untaxed, seven are worth 9.09."""
    _act(books, "set_match_tolerances", bill_needs_receipt=False)
    number = books.play("create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                        lines=[{"item": ROD, "quantity": "7", "rate": "1.4285", "taxes": ["INCL10"]}])["data"]["number"]
    if goods_first:
        for _ in range(7):
            books.receive(number, "1")
        books.bill(number, "7")
    else:
        for _ in range(7):
            books.bill(number, "1")
        books.receive(number, "7")

    assert books.balance(RECEIVED) == 0
    assert books.balance(VARIANCE) == Decimal(variance)
    assert books.balance("Tax payable — INCL10") == Decimal("0.91")


#: The walk where every bill takes the card's default (it claims the order's tax): how many steps of each seed
#: find all papers agreeing, at least.
AGREED = {0: 2, 1: 1, 2: 1, 3: 3}


@pytest.mark.parametrize("seed", range(4))
def test_a_walk_where_every_bill_claims_the_order_tax_leaves_price_variance_cents_only(books, monkeypatch, seed):
    seen = _walk(books, monkeypatch, 100 + seed, agree=True)
    assert seen["agreed"] >= AGREED[seed], seen


def _walk(books, monkeypatch, seed, agree=False) -> dict:
    rnd = random.Random(seed)
    seen = {"redone": 0, "old receipts": 0, "new receipts": 0, "strict": 0, "agreed": 0, "held": 0}
    books.play("add_tax_rate", name="INCL5", kind="purchase", rate="5", price_included=True)
    books.play("add_tax_rate", name="INCL20", kind="purchase", rate="20", price_included=True)
    _act(books, "set_match_tolerances", bill_needs_receipt=False, price_percent="1")
    price = rnd.choice(PRICES)
    number = books.play("create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                        lines=[{"item": ROD, "quantity": "60", "rate": price, "taxes": ["INCL10"]}])["data"]["number"]
    walk = Walk(books, price)
    receipts: list[str] = []
    bills: list[str] = []
    old = seed in UPDATED
    if old:
        monkeypatch.setattr(receipt_value, "terms", lambda ctx, line: receipt_value.Terms(None))
    for step in range(15):
        if old and step == 7:
            monkeypatch.undo()
            old = False
        kind = rnd.choice(["receive", "receive", "bill", "bill", "bill", "return", "credit", "cancel_bill",
                           "cancel_receipt", "redo"] if not agree else
                          ["receive", "receive", "bill", "bill", "bill", "return", "cancel_bill", "cancel_receipt"])
        if kind == "receive":
            out = _act(books, "receive_purchase_order", order=number,
                       lines=[{"line": 1, "received": str(rnd.randint(1, 4))}])
            if out["kind"] == "posted":
                receipts.append(out["data"]["number"])
                seen["old receipts" if old else "new receipts"] += 1
        elif kind == "bill":
            line = {"item": ROD, "quantity": str(rnd.randint(1, 3)), "order": number}
            claims = None if agree else rnd.choice(CLAIMS)
            if claims is not None:
                line["taxes"] = claims
            out = _act(books, "record_bill", supplier=SUPPLIER, lines=[line])
            if out["kind"] == "posted":
                bills.append(out["data"]["number"])
        elif kind == "return" and receipts:
            out = _act(books, "return_to_supplier", receipt=rnd.choice(receipts),
                       lines=[{"line": 1, "quantity": "1"}])
            walk.returned |= out["kind"] == "posted"
        elif kind == "credit" and bills:
            out = _act(books, "record_supplier_credit", bill=rnd.choice(bills),
                       lines=[{"item": ROD, "quantity": "1"}])
            walk.credited |= out["kind"] == "posted"
        elif kind == "cancel_bill" and bills:
            out = _act(books, "cancel_bill", bill=bills[-1])
            if out["kind"] == "posted":
                bills.pop()
        elif kind == "cancel_receipt" and receipts:
            out = _act(books, "cancel_purchase_receipt", receipt=receipts[-1])
            if out["kind"] == "posted":
                receipts.pop()
        walk.documents += 1
        walk.check()
    if seed in REDONE:
        _redo(books, walk, number)
        seen["redone"] = 1
    _even(books, walk, number)
    seen["strict"], seen["agreed"], seen["held"] = walk.strict, walk.agreed, walk.held
    return seen


def _even(books, walk: Walk, number: str) -> None:
    """The end of every walk: the line brought even with the card's defaults, so every received unit is billed."""
    left = _figures(books).u
    if left < 0:
        _act(books, "receive_purchase_order", order=number, lines=[{"line": 1, "received": str(-left)}])
    elif left > 0:
        _act(books, "record_bill", supplier=SUPPLIER, lines=[{"item": ROD, "quantity": str(left), "order": number}])
    walk.documents += 1
    walk.check()
    assert _figures(books).u == 0


def _redo(books, walk: Walk, number: str) -> None:
    """Two units billed without the tax before they come, received, that bill cancelled and made again with the
    card's default: the books end as if it had claimed the tax."""
    out = _act(books, "record_bill", supplier=SUPPLIER, lines=[{"item": ROD, "quantity": "2", "order": number,
                                                                 "taxes": []}])
    assert out["kind"] == "posted", out
    walk.check()
    _act(books, "receive_purchase_order", order=number, lines=[{"line": 1, "received": "2"}])
    walk.check()
    _act(books, "cancel_bill", bill=out["data"]["number"])
    walk.check()
    again = _act(books, "record_bill", supplier=SUPPLIER, lines=[{"item": ROD, "quantity": "2", "order": number}])
    assert again["kind"] == "posted", again
    walk.check()


@pytest.fixture
def books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    made = Books(engine)
    made.set_up()
    return made
