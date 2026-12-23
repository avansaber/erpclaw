"""A supplier credit on a bill with tax gives back a share of each stored tax.

Each figure the bill line stored, its amount, each tax row's base and amount, and what it cleared, is shared by the
units credited, cumulatively, so a line credited in full is turned back exactly. The credit stores its tax shares
as rows of its own, below zero, and the tax report then equals each tax account. Every write goes through the card
path, on the demo books.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_purchases import order_tables as ot
from erpclaw_stock import service as stock
from erpclaw_tax import report
from erpclaw_tax import tables_lines as lt
from erpclaw_tax import tables_rates as rt

SUPPLIER = "Copperline Metals"
ROD = "Brass Rod"
RECEIVED = "Stock Received Not Billed"
VARIANCE = "Purchase Price Variance"


def tax_account(name: str) -> str:
    return f"Tax payable — {name}"


class Books:
    def __init__(self, engine):
        self.engine, self.owner = engine, door.person(engine)

    def card(self, action, **fields) -> dict:
        card = door.act(self.engine, action, fields, self.owner)
        assert card["kind"] == "card", card
        return card

    def approve(self, card) -> dict:
        posted = door.approve(self.engine, card["card_id"], card["digest"], self.owner)
        assert posted["kind"] == "posted", posted
        return posted

    def play(self, action, **fields) -> dict:
        return self.approve(self.card(action, **fields))

    def refused(self, action, **fields) -> dict:
        out = door.act(self.engine, action, fields, self.owner)
        assert out["kind"] != "card", out
        return out

    def set_up(self, price="10.00"):
        self.play("add_supplier", name=SUPPLIER)
        self.play("add_item", name=ROD, price=price, unit="each", kind="stock", valuation_method="fifo")

    def tax(self, name, rate, included=False):
        self.play("add_tax_rate", name=name, kind="purchase", rate=rate, price_included=included)

    def order(self, quantity, rate, *taxes) -> str:
        line = {"item": ROD, "quantity": quantity, "rate": rate}
        if taxes:
            line["taxes"] = list(taxes)
        return self.play("create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                         lines=[line])["data"]["number"]

    def receive(self, number, quantity):
        out = door.act(self.engine, "receive_purchase_order",
                       {"order": number, "lines": [{"line": 1, "received": quantity}]}, self.owner)
        if out["kind"] == "card":
            out = self.approve(out)
        assert out["kind"] == "posted", out

    def bill(self, number, quantity, *taxes) -> str:
        return self.play("record_bill", supplier=SUPPLIER, lines=[
            {"item": ROD, "quantity": quantity, "order": number, "taxes": list(taxes)}])["data"]["number"]

    def credit_card(self, bill, quantity, **more) -> dict:
        return self.card("record_supplier_credit", bill=bill, lines=[{"item": ROD, "quantity": quantity}], **more)

    def credit(self, bill, quantity, **more) -> tuple[dict, dict]:
        card = self.credit_card(bill, quantity, **more)
        return card, self.approve(card)

    def give_back(self, quantity, receipt="PRN-2026-00001"):
        self.play("return_to_supplier", receipt=receipt, lines=[{"line": 1, "quantity": quantity}])

    def balance(self, account) -> Decimal:
        """Debits less credits on one account."""
        with self.engine.connect() as conn:
            rows = conn.execute(select(m.ledger_entry.c.debit, m.ledger_entry.c.credit).join(
                m.account, m.account.c.id == m.ledger_entry.c.account_id).where(m.account.c.name == account)).all()
        return sum((Decimal(str(d)) - Decimal(str(c)) for d, c in rows), Decimal(0))

    def supplier(self) -> Decimal:
        """What the supplier is owed: credits less debits on the payable account, for this supplier."""
        with self.engine.connect() as conn:
            party = conn.execute(select(m.party.c.id).where(m.party.c.name == SUPPLIER)).scalar_one()
            rows = conn.execute(select(m.ledger_entry.c.debit, m.ledger_entry.c.credit).where(
                m.ledger_entry.c.party_id == party)).all()
        return sum((Decimal(str(c)) - Decimal(str(d)) for d, c in rows), Decimal(0))

    def on_hand(self) -> tuple[Decimal, Decimal]:
        with self.engine.connect() as conn:
            ctx = company_ctx(conn)
            item = conn.execute(select(m.item.c.id).where(m.item.c.name == ROD)).scalar_one()
            held = stock.stock_on_hand(ctx, item, None)["warehouses"]
        return (sum((Decimal(str(w["qty"])) for w in held), Decimal(0)),
                sum((Decimal(str(w["value"])) for w in held), Decimal(0)))

    def posted(self, voucher_type) -> list[tuple[str, str, str]]:
        """(account, side, amount) of the newest posting of the voucher type."""
        with self.engine.connect() as conn:
            posting = conn.execute(select(m.posting.c.id).where(m.posting.c.voucher_type == voucher_type)
                                   .order_by(m.posting.c.seq.desc()).limit(1)).scalar_one()
            rows = conn.execute(select(m.account.c.name, m.ledger_entry.c.debit, m.ledger_entry.c.credit).join(
                m.ledger_entry, m.ledger_entry.c.account_id == m.account.c.id).where(
                m.ledger_entry.c.posting_id == posting)).all()
        return sorted((name, "debit", str(debit)) if Decimal(str(debit)) else (name, "credit", str(credit))
                      for name, debit, credit in rows)

    def credit_tax_rows(self, number) -> dict[str, tuple[str, str]]:
        """The tax-kind rows of one credit, by tax name: (base, amount)."""
        with self.engine.connect() as conn:
            credit = conn.execute(select(ot.supplier_credit.c.id).where(
                ot.supplier_credit.c.number == number)).scalar_one()
            rows = conn.execute(select(lt.tax_line.c.tax_rate_id, lt.tax_line.c.base, lt.tax_line.c.amount, lt.tax_line.c.direction,
                                       lt.tax_line.c.voucher_type, lt.tax_line.c.line_no)
                                .where(lt.tax_line.c.voucher_id == credit, lt.tax_line.c.kind == "tax")).all()
            names = self._rate_names(conn)
        out = {}
        for rate_id, base, amount, direction, voucher_type, line_no in rows:
            assert (direction, voucher_type, line_no) == ("in", "supplier_credit", 1)
            out[names.get(rate_id, rate_id)] = (str(base), str(amount))
        return out

    def _rate_names(self, conn) -> dict[str, str]:
        return dict(conn.execute(select(rt.tax_rate.c.id, rt.tax_rate.c.name)).all())

    def stored_tax(self, name, start=None, end=None) -> Decimal:
        """The tax report's "on bills" figure of one tax."""
        with self.engine.connect() as conn:
            rows = report.owed_by_tax(company_ctx(conn), start, end)
        return next(row.on_bills for row in rows if row.name == name)

    def account_between(self, account, start, end) -> Decimal:
        with self.engine.connect() as conn:
            rows = conn.execute(select(m.ledger_entry.c.debit, m.ledger_entry.c.credit).join(
                m.account, m.account.c.id == m.ledger_entry.c.account_id).join(
                m.posting, m.posting.c.id == m.ledger_entry.c.posting_id).where(
                m.account.c.name == account, m.posting.c.posting_date >= start,
                m.posting.c.posting_date <= end)).all()
        return sum((Decimal(str(d)) - Decimal(str(c)) for d, c in rows), Decimal(0))


def _rows(card) -> list[tuple[str, str]]:
    return [(row["label"], row["value"]) for row in card["rows"]]


@pytest.fixture
def books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    made = Books(engine)
    made.set_up()
    return made


def test_a_tax_on_top_is_credited_with_its_share_and_received_not_billed_ends_at_zero(books):
    books.tax("ADD10", "10")
    number = books.order("10", "10.00", "ADD10")
    books.receive(number, "10")
    bill = books.bill(number, "10", "ADD10")
    books.give_back("2")

    card, posted = books.credit(bill, "2")

    rows = _rows(card)
    assert ("Tax", "ADD10, on top: 2.00") in rows
    assert ("Total credit", "22.00 USD") in rows
    assert posted["data"]["total"] == "22.00"
    assert books.posted("supplier_credit") == sorted([
        (RECEIVED, "credit", "20.00"), (tax_account("ADD10"), "credit", "2.00"),
        (next(n for n, s, _ in books.posted("supplier_credit") if s == "debit"), "debit", "22.00")])
    assert books.supplier() == Decimal("88.00")
    assert books.balance(tax_account("ADD10")) == Decimal("8.00")
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0
    assert books.on_hand() == (Decimal("8"), Decimal("80.00"))
    assert books.credit_tax_rows("PCN-2026-00001") == {"ADD10": ("-20.00", "-2.00")}
    assert books.stored_tax("ADD10") == books.balance(tax_account("ADD10"))


# The worked example: 7 x 1.43, 10% and 5% in the price, 3% on top. Bill: line 10.01, base 8.70, taxes 0.87, 0.44
# and 0.26, total 10.27. Each credit: units, line, 10%, 5%, 3%, base, total.
WORKED = [("1", "1.43", "0.12", "0.06", "0.04", "1.24", "1.47"),
          ("2", "2.86", "0.25", "0.13", "0.07", "2.49", "2.93"),
          ("4", "5.72", "0.50", "0.25", "0.15", "4.97", "5.87")]


def test_the_worked_example_gives_every_figure_and_turns_the_bill_back_exactly(books):
    books.tax("INCL10", "10", included=True)
    books.tax("INCL5", "5", included=True)
    books.tax("ADD3", "3")
    number = books.order("7", "1.43", "INCL10", "INCL5", "ADD3")
    books.receive(number, "7")
    bill = books.bill(number, "7", "INCL10", "INCL5", "ADD3")
    assert books.supplier() == Decimal("10.27")
    books.give_back("7")
    cleared_before = Decimal(0)
    done = 0
    for n, (units, line, ten, five, three, base, total) in enumerate(WORKED, 1):
        card, posted = books.credit(bill, units)
        done += int(units)
        rows = _rows(card)
        assert ("Tax", f"INCL10, in the price: {ten} of the {line}") in rows
        assert ("Tax", f"INCL5, in the price: {five} of the {line}") in rows
        assert ("Tax", f"ADD3, on top: {three}") in rows
        assert ("Total credit", f"{total} USD") in rows
        assert posted["data"]["total"] == total
        assert books.credit_tax_rows(f"PCN-2026-{n:05d}") == {
            "INCL10": (f"-{base}", f"-{ten}"), "INCL5": (f"-{base}", f"-{five}"), "ADD3": (f"-{base}", f"-{three}")}
        # the goods came in at 8.70 (the tax in the price is left out of the stock value): the cleared share is
        # of 8.70
        cleared = (Decimal("8.70") * done / 7).quantize(Decimal("0.01")) - cleared_before
        cleared_before += cleared
        gap = Decimal(line) - Decimal(ten) - Decimal(five) - cleared
        want = {(RECEIVED, "credit", str(cleared)), (tax_account("INCL10"), "credit", ten),
                (tax_account("INCL5"), "credit", five), (tax_account("ADD3"), "credit", three)}
        if gap:
            want.add((VARIANCE, "credit" if gap > 0 else "debit", str(abs(gap))))
        got = books.posted("supplier_credit")
        assert set(got) - {row for row in got if row[2] == total and row[1] == "debit"} == want
    for name in ("INCL10", "INCL5", "ADD3"):
        assert books.balance(tax_account(name)) == 0
        assert books.stored_tax(name) == 0
    assert books.supplier() == 0
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0
    assert books.on_hand()[1] == 0


def test_a_credit_on_a_paid_bill_stays_open_and_the_next_bill_takes_it(books):
    books.tax("ADD10", "10")
    number = books.order("10", "10.00", "ADD10")
    books.receive(number, "10")
    bill = books.bill(number, "10", "ADD10")
    books.play("pay_supplier", supplier=SUPPLIER, amount="110.00", pay_from="Bank")
    books.give_back("2")

    card, _ = books.credit(bill, "2")

    rows = dict(_rows(card))
    assert rows["Left as credit"].startswith("22.00 USD")
    books.receive(number, "2")
    books.bill(number, "2", "ADD10")
    assert books.supplier() == 0
    assert books.balance(tax_account("ADD10")) == Decimal("10.00")
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0
    assert books.on_hand() == (Decimal("10"), Decimal("100.00"))


def test_a_credit_with_no_return_then_the_same_units_billed_again(books):
    books.tax("ADD10", "10")
    number = books.order("10", "10.00", "ADD10")
    books.receive(number, "10")
    bill = books.bill(number, "10", "ADD10")

    books.credit(bill, "2")
    books.bill(number, "2", "ADD10")

    assert books.supplier() == Decimal("110.00")
    assert books.balance(tax_account("ADD10")) == Decimal("10.00")
    assert books.stored_tax("ADD10") == Decimal("10.00")
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0
    assert books.on_hand() == (Decimal("10"), Decimal("100.00"))


def test_the_tax_report_equals_each_tax_account_with_the_credit_in_a_later_month(books, monkeypatch):
    books.tax("ADD10", "10")
    books.tax("INCL5", "5", included=True)
    number = books.order("10", "10.00", "ADD10", "INCL5")
    books.receive(number, "10")
    bill = books.bill(number, "10", "ADD10", "INCL5")
    november = (dt.date(2026, 11, 1), dt.date(2026, 11, 30))
    december = (dt.date(2026, 12, 1), dt.date(2026, 12, 31))
    for name in ("ADD10", "INCL5"):
        assert books.stored_tax(name, *november) == books.account_between(tax_account(name), *november) != 0
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-10")

    books.credit(bill, "3")

    for name, whole in (("ADD10", "9.52"), ("INCL5", "4.76")):
        assert books.stored_tax(name, *november) == books.account_between(tax_account(name), *november) \
            == Decimal(whole)
        assert books.stored_tax(name, *december) == books.account_between(tax_account(name), *december) < 0
        assert books.stored_tax(name) == books.balance(tax_account(name))


def test_a_foreign_bill_with_tax_still_says_the_currency(books):
    books.tax("ADD10", "10")
    foreign = books.play("record_bill", supplier=SUPPLIER, currency="EUR", rate="1.1", lines=[
        {"account": "Electricity", "amount": "100.00", "taxes": ["ADD10"]}])["data"]["number"]
    out = books.refused("record_supplier_credit", bill=foreign, lines=[{"bill_line": 1, "quantity": "1"}])
    assert out["code"] == "credit_currency", out


def test_the_tax_app_off_refuses_the_credit_in_the_preview_and_writes_nothing(books):
    books.tax("ADD10", "10")
    number = books.order("10", "10.00", "ADD10")
    books.receive(number, "10")
    bill = books.bill(number, "10", "ADD10")
    books.play("switch_off_plugin", plugin="tax")
    with books.engine.connect() as conn:
        credits_before = conn.execute(select(ot.supplier_credit.c.id)).all()
        postings_before = conn.execute(select(m.posting.c.id)).all()

    out = books.refused("record_supplier_credit", bill=bill, lines=[{"item": ROD, "quantity": "2"}])

    assert out["code"] == "credit_tax_app_off", out
    assert out["text"] == (f"{bill} carries tax, and the Tax app is switched off. Switch the Tax app on, then record "
                           "the credit.")
    with books.engine.connect() as conn:
        assert conn.execute(select(ot.supplier_credit.c.id)).all() == credits_before
        assert conn.execute(select(m.posting.c.id)).all() == postings_before
    books.play("switch_on_plugin", plugin="tax")
    books.credit(bill, "2")
    assert books.balance(tax_account("ADD10")) == Decimal("8.00")


def test_a_tax_stored_below_zero_gives_a_share_below_zero_on_the_other_side(books):
    """Three taxes of 5% in a price of 0.11 store 0.01, 0.01 and -0.01 (the last one takes the rounding rest). A bill
    posts each tax's sum over its lines, so the line sits beside a larger one; its credit gives -0.01 back."""
    names = ("INA5", "INB5", "INC5")
    for name in names:
        books.tax(name, "5", included=True)
    books.play("add_item", name="Brass Pin", price="11.50", unit="each", kind="stock", valuation_method="fifo")
    number = books.play("create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20", lines=[
        {"item": ROD, "quantity": "1", "rate": "0.11", "taxes": list(names)},
        {"item": "Brass Pin", "quantity": "1", "rate": "11.50", "taxes": list(names)}])["data"]["number"]
    books.approve(books.card("receive_purchase_order", order=number, lines=[
        {"line": 1, "received": "1"}, {"line": 2, "received": "1"}]))
    bill = books.play("record_bill", supplier=SUPPLIER, lines=[
        {"item": ROD, "quantity": "1", "order": number, "taxes": list(names)},
        {"item": "Brass Pin", "quantity": "1", "order": number, "taxes": list(names)}])["data"]["number"]
    whole = {name: books.balance(tax_account(name)) for name in names}
    assert sorted(whole.values()) == [Decimal("0.49"), Decimal("0.51"), Decimal("0.51")]
    books.give_back("1")

    books.credit(bill, "1")

    shares = books.credit_tax_rows("PCN-2026-00001")
    assert sorted(amount for _, amount in shares.values()) == ["-0.01", "-0.01", "0.01"]
    below = next(name for name, (_, amount) in shares.items() if amount == "0.01")
    assert {base for base, _ in shares.values()} == {"-0.10"}
    posted = books.posted("supplier_credit")
    assert (tax_account(below), "debit", "0.01") in posted
    for name in names:
        assert books.balance(tax_account(name)) == books.stored_tax(name) == Decimal("0.50")
    # the pin's goods came in without its 1.50 of tax in their price, so the claimed tax leaves no price difference
    assert books.balance(RECEIVED) == 0
    assert books.balance(VARIANCE) == 0
    assert books.supplier() == Decimal("11.50")


def test_two_credit_lines_on_one_bill_line_see_each_other(books):
    books.tax("INCL10", "10", included=True)
    books.tax("INCL5", "5", included=True)
    books.tax("ADD3", "3")
    number = books.order("7", "1.43", "INCL10", "INCL5", "ADD3")
    books.receive(number, "7")
    bill = books.bill(number, "7", "INCL10", "INCL5", "ADD3")
    books.give_back("7")

    books.credit(bill, "1")
    books.approve(books.card("record_supplier_credit", bill=bill, lines=[
        {"bill_line": 1, "quantity": "2"}, {"bill_line": 1, "quantity": "4"}]))

    for name in ("INCL10", "INCL5", "ADD3"):
        assert books.balance(tax_account(name)) == 0
        assert books.stored_tax(name) == 0
    assert books.supplier() == 0
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0


def test_a_bill_with_a_credit_and_tax_sends_its_cancel_to_another_credit(books):
    books.tax("ADD10", "10")
    number = books.order("10", "10.00", "ADD10")
    books.receive(number, "10")
    bill = books.bill(number, "10", "ADD10")
    books.credit(bill, "2")

    out = books.refused("cancel_bill", bill=bill)

    assert out["text"].endswith("To take back more of it, record another supplier credit for its item lines."), out


def test_undo_by_crediting_the_rest_then_act_again(books):
    """A credit has no cancel of its own; its undo is a new bill. The line is credited in full, billed again, and
    credited again."""
    books.tax("INCL10", "10", included=True)
    books.tax("ADD3", "3")
    number = books.order("7", "1.43", "INCL10", "ADD3")
    books.receive(number, "7")
    bill = books.bill(number, "7", "INCL10", "ADD3")
    books.credit(bill, "3")
    books.credit(bill, "4")
    for name in ("INCL10", "ADD3"):
        assert books.balance(tax_account(name)) == books.stored_tax(name) == 0

    again = books.bill(number, "7", "INCL10", "ADD3")
    books.credit(again, "3")

    for name, left in (("INCL10", "0.52"), ("ADD3", "0.15")):
        assert books.balance(tax_account(name)) == books.stored_tax(name) == Decimal(left)
    # three units are in and not billed, at their price less the tax in it (4.29 less 0.39); the goods came in
    # without the tax, so the claimed tax that stands leaves no price difference
    assert books.balance(RECEIVED) == Decimal("-3.90")
    assert books.balance(VARIANCE) == 0


# The worked example on a covered service line: the bill debits the expense account at the base (8.70). A credit
# gives back to it the line share less the shares of the taxes in the price, which can differ from the base share
# by a cent (1.43 - 0.12 - 0.06 = 1.25, base 1.24); the last credit turns it back exactly (1.25 + 7.45 = 8.70).
# Each credit: units, line, 10%, 5%, 3%, base, expense, total.
COVERED = [("1", "1.43", "0.12", "0.06", "0.04", "1.24", "1.25", "1.47"),
           ("6", "8.58", "0.75", "0.38", "0.22", "7.46", "7.45", "8.80")]


def test_a_covered_service_line_with_tax_gives_back_its_expense_and_each_tax_exactly(books):
    names = ("INCL10", "INCL5", "ADD3")
    books.tax("INCL10", "10", included=True)
    books.tax("INCL5", "5", included=True)
    books.tax("ADD3", "3")
    haulage = "Haulage"
    books.play("add_item", name=haulage, price="1.43", unit="each", kind="service")
    expense = "Electricity"
    before = {name: books.balance(name) for name in (expense, *map(tax_account, names))}
    number = books.play("create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20", lines=[
        {"item": haulage, "quantity": "7", "rate": "1.43", "account": expense, "taxes": list(names)}])["data"]["number"]
    bill = books.play("record_bill", supplier=SUPPLIER, lines=[
        {"item": haulage, "quantity": "7", "order": number, "taxes": list(names)}])["data"]["number"]
    assert books.supplier() == Decimal("10.27")
    assert books.balance(expense) - before[expense] == Decimal("8.70")
    for name, whole in (("INCL10", "0.87"), ("INCL5", "0.44"), ("ADD3", "0.26")):
        assert books.balance(tax_account(name)) - before[tax_account(name)] == Decimal(whole)

    for n, (units, line, ten, five, three, base, back, total) in enumerate(COVERED, 1):
        card = books.card("record_supplier_credit", bill=bill, lines=[{"item": haulage, "quantity": units}])
        rows = _rows(card)
        assert ("Tax", f"INCL10, in the price: {ten} of the {line}") in rows
        assert ("Tax", f"INCL5, in the price: {five} of the {line}") in rows
        assert ("Tax", f"ADD3, on top: {three}") in rows
        assert ("Total credit", f"{total} USD") in rows
        posted = books.approve(card)
        assert posted["data"]["total"] == total
        got = books.posted("supplier_credit")
        payable = [row for row in got if row[1] == "debit"]
        assert len(payable) == 1 and payable[0][2] == total, got
        assert set(got) - set(payable) == {
            (expense, "credit", back), (tax_account("INCL10"), "credit", ten),
            (tax_account("INCL5"), "credit", five), (tax_account("ADD3"), "credit", three)}, got
        assert books.credit_tax_rows(f"PCN-2026-{n:05d}") == {
            "INCL10": (f"-{base}", f"-{ten}"), "INCL5": (f"-{base}", f"-{five}"), "ADD3": (f"-{base}", f"-{three}")}

    for name in (expense, *map(tax_account, names)):
        assert books.balance(name) == before[name], name
    for name in names:
        assert books.stored_tax(name) == books.balance(tax_account(name))
    assert books.supplier() == 0
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0
