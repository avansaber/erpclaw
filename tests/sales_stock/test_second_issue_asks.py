"""The goods a sales order has delivered are never taken out of stock a second time in silence: whatever would issue
them again shows a card that names the order, also when the owner has set a posting limit.

Stark Manufacturing in USD: Steel Beam at 50.00 and Copper Wire at 28.00 are kept in stock (10 of each on hand,
received at 30.00 and 18.00). The posting limit is 500.00, above every amount here.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals, door
from erpclaw_core.plugins import REGISTRY
from erpclaw_sales import tables as sales_t

from tests.sales_stock.sales_books import Books
from tests.sales_stock.test_bill_delivered_order import (ACME, _approve, _by_item, _card, _cost_of_goods_sold,
                                                         _deliver, _on_hand, _order, _post, _rows, _warning,
                                                         _warnings, books)  # noqa: F401 (the books fixture)

D = Decimal
WITHIN = "Posted within the owner's limit, without a card."
UNMOVED = (D("6"), D("180.00"))  # Steel Beam after the one delivery of 4


def _limit(eng, owner, amount: str = "500.00") -> None:
    _post(eng, owner, "set_policy_limit", {"amount": amount})


def _within(eng, owner, action, fields) -> dict:
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "posted", out
    assert WITHIN in out["text"], out
    return out


def _invoices(eng) -> int:
    with eng.connect() as conn:
        return conn.execute(select(func.count()).select_from(sales_t.invoice)).scalar_one()


def _delivered(eng, owner, customer=ACME, **quantities) -> str:
    """An order, delivered in full; both may post within a limit."""
    number = _post_or_within(eng, owner, "create_sales_order", _by_item(customer, **quantities))["data"]["number"]
    _post_or_within(eng, owner, "deliver_order", {"order": number})
    return number


def _quote(eng, owner, customer=ACME, **quantities) -> str:
    return _post_or_within(eng, owner, "create_estimate", _by_item(customer, **quantities))["data"]["number"]


def _post_or_within(eng, owner, action, fields) -> dict:
    out = door.act(eng, action, dict(fields), owner)
    return _approve(eng, owner, out) if out["kind"] == "card" else out


def _run_warning(number: str, goods: str, runs: str, those: str = "that run") -> str:
    takes = "takes" if those == "that run" else "take"
    return (f"Sales order {number} has delivered {goods} to {ACME} that is not invoiced yet. {runs} {takes} the goods "
            "out of stock again. To bill the delivery instead, do not approve this card, ask to invoice sales order "
            f"{number} and skip {those}.")


# ---------------------------------------------------------------- an invoice by item

def test_an_invoice_by_item_within_the_limit_asks_and_moves_nothing(books):
    eng, owner = books
    _limit(eng, owner)
    number = _delivered(eng, owner, Steel_Beam=4)

    card = _card(eng, owner, "create_invoice", _by_item(Steel_Beam=4))
    assert _warnings(card) == [_warning(number, "4 Steel Beam")]
    assert _invoices(eng) == 0
    assert _on_hand(eng, "Steel Beam") == UNMOVED
    assert _cost_of_goods_sold(eng) == D("120.00")

    # the order's own invoice, and an invoice with no such warning, still post within the limit
    billed = _within(eng, owner, "create_invoice", {"customer": ACME, "order": number})
    assert billed["data"]["total"] == "200.00"
    assert _on_hand(eng, "Steel Beam") == UNMOVED
    _within(eng, owner, "create_invoice", _by_item(Copper_Wire=1))
    _within(eng, owner, "create_invoice", _by_item(customer="Hooli", Steel_Beam=1))
    _within(eng, owner, "create_invoice", _by_item(Steel_Beam=2))  # billed now, so nothing warns
    assert _on_hand(eng, "Steel Beam") == (D("3"), D("90.00"))


def test_a_draft_by_item_within_the_limit_asks(books):
    eng, owner = books
    _limit(eng, owner)
    number = _delivered(eng, owner, Steel_Beam=4)
    card = _card(eng, owner, "create_invoice", {**_by_item(Steel_Beam=4), "submit": False})
    assert _warnings(card) == [_warning(number, "4 Steel Beam")]
    assert _invoices(eng) == 0


def test_submitting_a_draft_within_the_limit_asks_and_moves_nothing(books):
    eng, owner = books
    _limit(eng, owner)
    steel = _post_or_within(eng, owner, "create_invoice", {**_by_item(Steel_Beam=4), "submit": False})
    wire = _post_or_within(eng, owner, "create_invoice", {**_by_item(Copper_Wire=4), "submit": False})
    number = _delivered(eng, owner, Steel_Beam=4)

    card = _card(eng, owner, "submit_invoice", {"invoice": steel["data"]["number"]})
    assert _warnings(card) == [_warning(number, "4 Steel Beam")]
    assert _on_hand(eng, "Steel Beam") == UNMOVED
    assert _cost_of_goods_sold(eng) == D("120.00")

    _within(eng, owner, "submit_invoice", {"invoice": wire["data"]["number"]})
    assert _on_hand(eng, "Copper Wire") == (D("6"), D("108.00"))


# ---------------------------------------------------------------- a converted quote

def test_converting_a_quote_of_delivered_goods_asks_and_names_the_order(books):
    eng, owner = books
    steel = _quote(eng, owner, Steel_Beam=4)
    wire = _quote(eng, owner, Copper_Wire=2)
    other = _quote(eng, owner, "Hooli", Steel_Beam=1)
    number = _delivered(eng, owner, Steel_Beam=4)
    _limit(eng, owner)

    card = _card(eng, owner, "convert_estimate", {"estimate": steel})
    assert card["title"] == "Convert a quote to an invoice"
    assert _warnings(card) == [_warning(number, "4 Steel Beam")]
    assert _invoices(eng) == 0
    assert _on_hand(eng, "Steel Beam") == UNMOVED
    assert _cost_of_goods_sold(eng) == D("120.00")

    _within(eng, owner, "convert_estimate", {"estimate": wire})
    _within(eng, owner, "convert_estimate", {"estimate": other})
    assert _on_hand(eng, "Steel Beam") == (D("5"), D("150.00"))

    # the owner may still sell the same items once more (the books moved on, so the card is made again)
    _approve(eng, owner, _card(eng, owner, "convert_estimate", {"estimate": steel}))
    assert _on_hand(eng, "Steel Beam") == (D("1"), D("30.00"))


def test_converting_to_a_draft_issues_nothing_and_its_submission_asks(books):
    eng, owner = books
    quote = _quote(eng, owner, Steel_Beam=4)
    number = _delivered(eng, owner, Steel_Beam=4)
    _limit(eng, owner)

    draft = _within(eng, owner, "convert_estimate", {"estimate": quote, "submit": False})
    assert _on_hand(eng, "Steel Beam") == UNMOVED
    card = _card(eng, owner, "submit_invoice", {"invoice": draft["data"]["number"]})
    assert _warnings(card) == [_warning(number, "4 Steel Beam")]


def test_a_delivery_after_the_quote_card_makes_a_fresh_card_that_warns(books):
    eng, owner = books
    quote = _quote(eng, owner, Steel_Beam=4)
    number = _order(eng, owner, Steel_Beam=4)
    card = _card(eng, owner, "convert_estimate", {"estimate": quote})
    assert _warnings(card) == []
    _deliver(eng, owner, number)

    again = door.approve(eng, card["card_id"], card["digest"], owner)
    assert again["kind"] == "card", again
    assert _warnings(again) == [_warning(number, "4 Steel Beam")]
    assert _invoices(eng) == 0
    assert _on_hand(eng, "Steel Beam") == UNMOVED


# ---------------------------------------------------------------- repeating invoices

def test_the_card_of_the_repeating_run_names_the_order(books):
    eng, owner = books
    schedule = {"unit": "month", "start_date": "2026-11-15"}
    _post(eng, owner, "create_recurring_invoice", {**_by_item(Steel_Beam=4), **schedule})
    _post(eng, owner, "create_recurring_invoice", {**_by_item("Hooli", Steel_Beam=1), **schedule})
    number = _delivered(eng, owner, Steel_Beam=4)
    _limit(eng, owner, "5000.00")

    card = _card(eng, owner, "make_due_invoices", {})
    assert _warnings(card) == [_run_warning(number, "4 Steel Beam", "REC-2026-00001 run 0")]
    assert _invoices(eng) == 0
    assert _on_hand(eng, "Steel Beam") == UNMOVED
    assert ["Due on or before", "15 Nov 2026"] in _rows(card)

    _approve(eng, owner, card)
    assert _on_hand(eng, "Steel Beam") == (D("1"), D("30.00"))


def test_one_warning_for_two_runs_of_the_same_order(books, monkeypatch):
    eng, owner = books
    _post(eng, owner, "create_recurring_invoice",
          {**_by_item(Steel_Beam=1), "unit": "month", "start_date": "2026-11-15"})
    number = _delivered(eng, owner, Steel_Beam=4)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-15")

    card = _card(eng, owner, "make_due_invoices", {})
    assert _warnings(card) == [_run_warning(number, "4 Steel Beam",
                                            "REC-2026-00001 run 0 and REC-2026-00001 run 1", "those runs")]


def test_a_run_saved_as_a_draft_warns_when_it_is_submitted(books):
    eng, owner = books
    _post(eng, owner, "create_recurring_invoice",
          {**_by_item(Steel_Beam=4), "unit": "month", "start_date": "2026-11-15", "submit": False})
    number = _delivered(eng, owner, Steel_Beam=4)

    card = _card(eng, owner, "make_due_invoices", {})
    assert _warnings(card) == []
    made = _approve(eng, owner, card)["data"]["invoices"][0]["invoice"]
    _limit(eng, owner)
    assert _warnings(_card(eng, owner, "submit_invoice", {"invoice": made})) == [_warning(number, "4 Steel Beam")]


def _short_run_warning(number: str, runs: str, customer: str = ACME, note: str = "") -> str:
    return (f"Order {number} delivered goods to {customer}, not invoiced yet. {runs} take those goods from stock "
            f"again. To bill the order instead{note}, do not approve; invoice {number} and skip those runs.")


NOTE = " (name any tax due)"


@pytest.mark.parametrize("taxed", [False, True])
def test_a_shortened_run_warning_still_names_the_customer_and_the_runs(books, monkeypatch, taxed):
    eng, owner = books
    if taxed:
        _post(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "10"})
    for _ in range(2):
        _post(eng, owner, "create_recurring_invoice",
              {**_by_item(Steel_Beam=1), "unit": "month", "start_date": "2026-11-15"})
    number = _delivered(eng, owner, Steel_Beam=4)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-15")

    card = _card(eng, owner, "make_due_invoices", {})
    warnings = _warnings(card)
    # the schedules were made in books with a sales tax, with no tax for the beam and no word that says why: the card
    # of the run says so, once for the item
    unknown = ["Steel Beam has no tax, and the books do not know why. Change the repeating invoice to set one."]
    assert warnings == [_short_run_warning(number, "REC-2026-00001 runs 0, 1; REC-2026-00002 runs 0, 1",
                                           note=NOTE if taxed else ""), *(unknown if taxed else [])]
    assert len(warnings[0]) <= 300


@pytest.mark.parametrize("length", [60, 140])
def test_a_very_long_customer_name_keeps_the_customer_and_the_runs_in_the_warning(books, monkeypatch, length):
    eng, owner = books
    customer = ("Northern And Southern Amalgamated Fabrication " * 4)[:length].strip()
    _post(eng, owner, "add_customer", {"name": customer})
    for _ in range(3):
        _post(eng, owner, "create_recurring_invoice",
              {**_by_item(customer, Steel_Beam=1), "unit": "month", "start_date": "2026-11-15"})
    number = _delivered(eng, owner, customer, Steel_Beam=4)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-15")

    warnings = _warnings(_card(eng, owner, "make_due_invoices", {}))
    assert len(warnings) == 1 and len(warnings[0]) <= 300, warnings
    assert number in warnings[0] and customer[:40] in warnings[0]
    assert "Each of their runs here" in warnings[0] or "REC-2026-00003 runs 0, 1" in warnings[0]
    assert "skip those runs" in warnings[0]


# ---------------------------------------------------------------- books with a sales tax

def test_the_second_issue_warnings_say_to_name_the_tax_on_the_orders_invoice(books):
    eng, owner = books
    _post(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "10"})
    quote = _quote(eng, owner, Steel_Beam=4)
    number = _delivered(eng, owner, Steel_Beam=4)
    plain = (f"Sales order {number} has delivered 4 Steel Beam to {ACME} that is not invoiced yet. This invoice takes "
             f"the goods out of stock again. To bill the delivery instead{NOTE}, do not approve this card and ask to "
             f"invoice sales order {number}.")

    # an invoice, a quote's invoice and a draft without a tax, in books with a sales tax, say that they add none:
    # one warning more
    no_tax = "This invoice adds no tax. If tax is due, name it and ask for a new card."
    assert _warnings(_card(eng, owner, "create_invoice", _by_item(Steel_Beam=4))) == [no_tax, plain]
    assert _warnings(_card(eng, owner, "convert_estimate", {"estimate": quote})) == [no_tax, plain]
    draft = _post_or_within(eng, owner, "create_invoice", {**_by_item(Steel_Beam=4), "submit": False})
    assert _warnings(_card(eng, owner, "submit_invoice", {"invoice": draft["data"]["number"]})) == [no_tax, plain]

    _post(eng, owner, "set_customer_tax_exempt", {"customer": ACME, "exempt": True})
    assert _warnings(_card(eng, owner, "create_invoice", _by_item(Steel_Beam=4))) == [
        plain.replace(NOTE, "")]


# ---------------------------------------------------------------- a card holds its warnings

def test_the_orders_of_many_customers_still_make_a_card_of_the_repeating_run(engine, monkeypatch):
    """The limit of warnings is the card's, not each customer's: 5 customers with 11 open orders each."""
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-15")
    b = Books(engine, "Many Orders Co")
    b.warehouse("Main", b.stock_account("1131", "Raw Materials"), default=True)
    b.item("Steel Beam", "50.00")
    b.receive("Steel Beam", "Main", "100", "30.00", date(2026, 1, 1))
    numbers = []
    for n in range(1, 6):
        b.customer(f"Customer {n}")
        b.run("create_recurring_invoice", customer=f"Customer {n}", items=[{"item": "Steel Beam", "quantity": 1}],
              unit="month", start_date="2026-12-15")
        for _ in range(11):
            _, order = b.run("create_sales_order", customer=f"Customer {n}",
                             items=[{"item": "Steel Beam", "quantity": 1}])
            numbers.append(order.data["number"])
            b.run("deliver_order", order=numbers[-1])

    out = approvals.propose(b.engine, REGISTRY.contracts["make_due_invoices"], {}, company_id=b.company)
    assert out.status == "card", out
    warnings = [w for w in out.card["warnings"] if "sales order" in w.lower()]
    assert len(warnings) == 11, warnings
    assert [w.split()[2] for w in warnings[:10]] == numbers[:10]
    assert warnings[10] == ("45 more sales orders have delivered some of these goods to customers on this card "
                            "that are not invoiced yet.")



def test_a_long_warning_and_many_orders_still_make_a_card(engine):
    """A card takes 50 warnings of 300 characters: many long item names and many orders must not refuse it."""
    b = Books(engine, "Long Names Co")
    b.warehouse("Main", b.stock_account("1131", "Raw Materials"), default=True)
    customer = "The Northern And Southern Amalgamated Fabrication Company"
    b.customer(customer)
    names = [f"Galvanised Structural Steel Beam Section Type {n}" for n in range(1, 7)]
    for name in names:
        b.item(name, "50.00")
        b.receive(name, "Main", "100", "30.00", date(2026, 1, 1))
    items = [{"item": name, "quantity": 1} for name in names]
    numbers = []
    for _ in range(12):
        _, order = b.run("create_sales_order", customer=customer, items=items)
        numbers.append(order.data["number"])
        b.run("deliver_order", order=numbers[-1])

    out = approvals.propose(b.engine, REGISTRY.contracts["create_invoice"], {"customer": customer, "items": items},
                            company_id=b.company)
    assert out.status == "card", out
    warnings = out.card["warnings"]
    assert all(len(w) <= 300 for w in warnings), warnings
    assert warnings[0] == (
        f"Sales order {numbers[0]} has delivered some of these goods to this customer that are not invoiced yet. "
        "This invoice takes the goods out of stock again. To bill the delivery instead, do not approve this card "
        f"and ask to invoice sales order {numbers[0]}.")
    assert [w.split()[2] for w in warnings[:10]] == numbers[:10]
    assert warnings[10:] == ["2 more sales orders have delivered some of these goods to this customer that are not "
                             f"invoiced yet: {numbers[10]} and {numbers[11]}."]
