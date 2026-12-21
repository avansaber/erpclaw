"""A changed purchase order keeps the taxes on its lines.

The demo books with five purchase taxes (percent, fixed per unit, included in the price, a second percent and 0%),
and a second company in euros in the same books with its own tax of the same name at another rate. Every write
goes through the card path: propose for one company, then approve.
"""
from __future__ import annotations

import json
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import tables as t
from erpclaw_tax import tables_rates as rt

SUPPLIER = "Copperline Metals"
DELIVERY = "2026-11-20"
NEW_DAY = "2026-11-27"
HOUR, DESK, VISIT, BOOKLET, EXTRA = "Survey Hour", "Desk Rental", "Site Visit", "Booklet", "Courier Run"
TAXES = (("VAT10", {"rate": "10"}), ("STATE5", {"rate": "5"}), ("LEVY2", {"fixed": "2.00"}),
         ("INCL20", {"rate": "20", "price_included": True}), ("ZERO0", {"rate": "0"}))


class Company:
    def __init__(self, engine, name: str, taxes=TAXES):
        self.engine = engine
        self.owner = door.person(engine)
        with engine.connect() as conn:
            self.id = conn.execute(select(m.company.c.id).where(m.company.c.name == name)).scalar_one()
        self.play("add_supplier", name=SUPPLIER)
        for tax, how in taxes:
            self.play("add_tax_rate", name=tax, kind="purchase", **how)
        for item in (HOUR, DESK, VISIT, BOOKLET, EXTRA):
            self.play("add_item", name=item, price="10.00")

    def card(self, tool, **fields):
        out = approvals.propose(self.engine, REGISTRY.contracts[tool], fields, principal=self.owner,
                                company_id=self.id)
        assert out.status == "card", (tool, out.status, out.text)
        return out

    def approve(self, card):
        out = approvals.approve(self.engine, card.approval_id, card.digest)
        assert out.status == "committed", (out.status, out.text)
        return out

    def play(self, tool, **fields):
        return self.approve(self.card(tool, **fields))

    def refusal(self, tool, **fields) -> Refusal:
        with pytest.raises(Refusal) as refused:
            approvals.propose(self.engine, REGISTRY.contracts[tool], fields, principal=self.owner,
                              company_id=self.id)
        return refused.value

    def order(self, *lines) -> str:
        return self.play("create_purchase_order", supplier=SUPPLIER, delivery_date=DELIVERY,
                         lines=list(lines)).data["number"]

    def change(self, number, **fields):
        card = self.card("change_purchase_order", order=number, **fields)
        self.approve(card)
        return _rows(card)

    def row(self, number) -> dict:
        with self.engine.connect() as conn:
            return dict(conn.execute(select(ot.purchase_order).where(
                ot.purchase_order.c.company_id == self.id, ot.purchase_order.c.number == number)).mappings().one())

    def figures(self, number) -> tuple[str, str, str]:
        order = self.row(number)
        return str(order["untaxed"]), str(order["tax"]), str(order["total"])

    def document(self, number) -> tuple[str, str, str]:
        """The subtotal and total of the order's document model, and its total as the read answers it."""
        from erpclaw_core.common import company_ctx
        from erpclaw_purchases.order_document import PurchaseOrderDocument, get_purchase_order_document, order_model

        with self.engine.connect() as conn:
            ctx = company_ctx(conn, company_id=self.id)
            model = order_model(ctx, self.row(number))
            read = get_purchase_order_document(ctx, PurchaseOrderDocument(order=number))
        return model["money"]["subtotal"], model["money"]["total"], read.data["total"]

    def bill(self, *lines):
        card = self.card("record_bill", supplier=SUPPLIER, lines=list(lines))
        out = self.approve(card)
        with self.engine.connect() as conn:
            total = conn.execute(select(t.purchase_bill.c.total).where(
                t.purchase_bill.c.company_id == self.id,
                t.purchase_bill.c.number == out.data["number"])).scalar_one()
        return str(total), card


def _rows(card) -> dict[str, list[str]]:
    rows: dict[str, list[str]] = {}
    for label, value in card.card["lines"]:
        rows.setdefault(label, []).append(value)
    return rows


def _money_rows(rows) -> list[str]:
    return [rows[label][0] for label in
            ("Old untaxed", "Old tax", "Old total", "New untaxed", "New tax", "New total")]


def _line(item, quantity, rate, *taxes, **more):
    line = {"item": item, "quantity": quantity, "rate": rate, "account": "6200", **more}
    if taxes:
        line["taxes"] = list(taxes)
    return line


def _billed(item, quantity, number, **more):
    return {"item": item, "quantity": quantity, "order": number, **more}


def _four_lines(company) -> str:
    """Untaxed 319.99, tax 43.00, total 362.99."""
    return company.order(_line(HOUR, "3", "33.33", "VAT10", "STATE5"), _line(DESK, "10", "12.00", "INCL20"),
                         _line(VISIT, "4", "25.00", "LEVY2"), _line(BOOKLET, "2", "10.00", "ZERO0"))


@pytest.fixture
def day(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")


@pytest.fixture
def company(day, engine):
    return Company(engine, "Stark Manufacturing")


@pytest.fixture
def two(company):
    create_company(company.engine, "Other Co", currency="EUR")
    return company, Company(company.engine, "Other Co", taxes=(("VAT10", {"rate": "19"}),))


def _change_the_four(company, number):
    return company.change(number, lines=[{"line": 1, "quantity": "5"}, {"line": 2, "quantity": "7"},
                                         {"line": 3, "rate": "30.00"}],
                          add_lines=[_line(EXTRA, "1", "50.00", "VAT10")])


def test_a_changed_order_keeps_each_lines_taxes_on_the_new_amounts(company):
    number = _four_lines(company)
    assert company.figures(number) == ("319.99", "43.00", "362.99")

    rows = _change_the_four(company, number)

    # line 1: 166.65 + VAT10 16.67 + STATE5 8.33; line 2: 84.00 with 14.00 inside; line 3: 120.00 + 4 x 2.00
    assert company.figures(number) == ("426.65", "52.00", "478.65")
    assert _money_rows(rows) == ["319.99 USD", "43.00 USD", "362.99 USD", "426.65 USD", "52.00 USD", "478.65 USD"]
    assert rows["Tax"] == ["INCL20 on 70.00 = 14.00", "LEVY2 on 120.00 = 8.00", "STATE5 on 166.65 = 8.33",
                           "VAT10 on 216.65 = 21.67"]
    assert company.document(number) == ("426.65", "478.65", "478.65")


def test_the_bill_made_from_a_changed_order_takes_its_taxes(company):
    number = _four_lines(company)
    _change_the_four(company, number)

    total, card = company.bill(_billed(HOUR, "5", number), _billed(DESK, "7", number),
                               _billed(VISIT, "4", number), _billed(BOOKLET, "2", number),
                               _billed(EXTRA, "1", number))

    assert total == "478.65"
    filled = {p["field"]: p["value"] for p in card.card.get("filled_in", [])}
    assert filled["lines.0.taxes"] == "STATE5, VAT10"
    assert filled["lines.2.taxes"] == "LEVY2"


@pytest.mark.postgres_only(reason="two companies in one books")
def test_each_company_keeps_its_own_tax_on_a_changed_order_and_its_bill(two):
    company, other = two
    number = company.order(_line(HOUR, "2", "50.00", "VAT10"))
    theirs = other.order(_line(HOUR, "2", "50.00", "VAT10"))
    assert other.figures(theirs) == ("100.00", "19.00", "119.00")

    rows = other.change(theirs, lines=[{"line": 1, "quantity": "3"}])

    assert _money_rows(rows) == ["100.00 EUR", "19.00 EUR", "119.00 EUR", "150.00 EUR", "28.50 EUR", "178.50 EUR"]
    assert other.figures(theirs) == ("150.00", "28.50", "178.50")
    assert other.document(theirs) == ("150.00", "178.50", "178.50")
    assert company.figures(number) == ("100.00", "10.00", "110.00")
    assert other.bill(_billed(HOUR, "3", theirs))[0] == "178.50"
    assert company.bill(_billed(HOUR, "2", number))[0] == "110.00"


def test_a_bill_line_that_names_its_own_taxes_or_none_does_not_take_the_orders(company):
    number = company.order(_line(HOUR, "2", "50.00", "VAT10"), _line(DESK, "1", "40.00", "VAT10"))

    total, card = company.bill(_billed(HOUR, "2", number, taxes=[]), _billed(DESK, "1", number, taxes=["STATE5"]))

    assert total == "142.00"
    assert not [p for p in card.card.get("filled_in", []) if p["field"].endswith(".taxes")]


def test_a_date_or_a_note_alone_changes_no_amount(company):
    number = _four_lines(company)

    rows = company.change(number, delivery_date=NEW_DAY, terms_note="Thirty days",
                          lines=[{"line": 1, "expected_date": NEW_DAY, "description": "Second floor"}])

    assert company.figures(number) == ("319.99", "43.00", "362.99")
    assert _money_rows(rows) == ["319.99 USD", "43.00 USD", "362.99 USD"] * 2


def test_a_change_names_other_taxes_or_none_for_a_line(company):
    number = _four_lines(company)

    rows = company.change(number, lines=[{"line": 1, "taxes": ["STATE5"]}, {"line": 2, "taxes": []}])

    # line 1: 99.99 + 5.00; line 2: 120.00 with no tax; line 3: 100.00 + 8.00; line 4: 20.00 + 0.00
    assert rows["Line 1 tax"] == ["STATE5, VAT10 → STATE5"]
    assert rows["Line 2 tax"] == ["INCL20 → none"]
    assert company.figures(number) == ("339.99", "13.00", "352.99")


@pytest.mark.parametrize("names", [[""], ["VAT10", "  "]], ids=["empty", "beside-a-name"])
def test_a_blank_tax_name_on_a_changed_line_is_refused(company, names):
    number = company.order(_line(HOUR, "2", "50.00", "VAT10"))

    out = company.refusal("change_purchase_order", order=number, lines=[{"line": 1, "taxes": names}])

    assert out.message == "A tax name is blank. Name the tax, or leave it out."
    assert company.figures(number) == ("100.00", "10.00", "110.00")


def test_naming_the_taxes_a_line_has_changes_nothing(company):
    number = company.order(_line(HOUR, "2", "50.00", "VAT10"))

    out = company.refusal("change_purchase_order", order=number, lines=[{"line": 1, "taxes": ["vat10"]}])

    assert out.code == "nothing_to_change"


def test_the_owner_puts_back_a_tax_an_order_lost(company):
    number = company.order(_line(HOUR, "2", "50.00"))
    _as_made_before(company, number)

    company.change(number, lines=[{"line": 1, "taxes": ["VAT10"]}])

    assert company.figures(number) == ("100.00", "10.00", "110.00")


def test_a_partly_billed_order_keeps_what_was_billed_and_bills_the_rest_with_its_tax(company):
    number = company.order(_line(HOUR, "10", "12.00", "VAT10", "LEVY2"))
    first, _ = company.bill(_billed(HOUR, "4", number))
    assert first == "60.80"

    company.change(number, lines=[{"line": 1, "quantity": "12"}])

    assert company.figures(number) == ("144.00", "38.40", "182.40")
    rest, _ = company.bill(_billed(HOUR, "8", number))
    assert rest == "121.60"
    with company.engine.connect() as conn:
        totals = sorted(str(v) for v in conn.execute(select(t.purchase_bill.c.total)).scalars()
                        if str(v) in ("60.80", "121.60"))
    assert totals == ["121.60", "60.80"]


def test_a_partly_received_order_keeps_its_tax(company):
    company.play("add_item", name="Brass Rod", price="18.00", unit="each", kind="stock",
                 valuation_method="fifo")
    number = company.order({"item": "Brass Rod", "quantity": "10", "rate": "18.00", "taxes": ["VAT10"]})
    company.play("receive_purchase_order", order=number, lines=[{"line": 1, "received": "4"}])

    company.change(number, lines=[{"line": 1, "quantity": "12"}])

    assert company.figures(number) == ("216.00", "21.60", "237.60")
    assert company.row(number)["status"] == "partly_received"
    assert company.bill(_billed("Brass Rod", "4", number))[0] == "79.20"


def _as_made_before(company, number, *, forget_the_card=False):
    """The order as books made before its lines kept their taxes hold it: nothing on the lines."""
    order = company.row(number)
    with company.engine.begin() as conn:
        conn.execute(update(ot.purchase_order_line).where(
            ot.purchase_order_line.c.order_id == order["id"]).values(taxes=None))
        if forget_the_card:
            conn.execute(update(ot.purchase_order).where(ot.purchase_order.c.id == order["id"]).values(
                tax=Decimal("9.99"), total=Decimal(order["total"]) - Decimal(order["tax"]) + Decimal("9.99")))


def test_an_order_made_before_takes_its_taxes_from_the_card_that_made_it(company):
    number = _four_lines(company)
    _as_made_before(company, number)

    company.change(number, lines=[{"line": 1, "quantity": "5"}])

    # line 1: 166.65 + 16.67 + 8.33; the other lines as they were
    assert company.figures(number) == ("386.65", "53.00", "439.65")
    with company.engine.connect() as conn:
        stored = conn.execute(select(ot.purchase_order_line.c.taxes).where(
            ot.purchase_order_line.c.order_id == company.row(number)["id"]).order_by(
            ot.purchase_order_line.c.line_no)).scalars().all()
        names = dict(conn.execute(select(rt.tax_rate.c.id, rt.tax_rate.c.name)).all())
    assert [sorted(names[i] for i in json.loads(v)) for v in stored] == [
        ["STATE5", "VAT10"], ["INCL20"], ["LEVY2"], ["ZERO0"]]


def test_an_order_whose_taxes_cannot_be_known_asks_for_them(company):
    number = company.order(_line(HOUR, "2", "50.00", "VAT10"))
    _as_made_before(company, number, forget_the_card=True)

    out = company.refusal("change_purchase_order", order=number, lines=[{"line": 1, "quantity": "3"}])

    assert out.message == (f"{number} has tax on it, but the books do not say which tax line 1 has. "
                        "Name the taxes on each line that stays, or [] for none.")
    company.change(number, delivery_date=NEW_DAY)
    assert company.figures(number) == ("100.00", "9.99", "109.99")
    company.change(number, lines=[{"line": 1, "quantity": "3", "taxes": ["VAT10"]}])
    assert company.figures(number) == ("150.00", "15.00", "165.00")
