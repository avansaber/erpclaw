"""A delivered sales order is billed in the chat by its number, and its goods are not issued a second time
without the card saying so.

Stark Manufacturing in USD: Steel Beam at 50.00 and Copper Wire at 28.00 are kept in stock (10 of each on hand,
received at 30.00 and 18.00), Consulting at 150.00 is a service. Every change is one card through the door.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_core import approvals, db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.masters import find_customer, find_item
from erpclaw_core.plugins import REGISTRY
from erpclaw_sales import service, stock_sales
from erpclaw_sales import tables as sales_t
from erpclaw_stock import service as stock
from erpclaw_stock import tables as st

from tests.sales_stock.sales_books import Books

D = Decimal
ORDER = "SO-2026-00001"
ACME = "Acme Corporation"
DELIVERED_LINE = ["Stock", "These goods were already delivered; they are not issued from stock again."]


def _warning(number: str, goods: str, customer: str = ACME) -> str:
    return (f"Sales order {number} has delivered {goods} to {customer} that is not invoiced yet. This invoice "
            "takes the goods out of stock again. To bill the delivery instead, do not approve this card and ask "
            f"to invoice sales order {number}.")


@pytest.fixture
def books(monkeypatch):
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        monkeypatch.setenv("ERPCLAW_TODAY", "2025-01-01")
        _post(eng, owner, "set_up_company",
              {"name": "Stark Manufacturing", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        for name in (ACME, "Hooli"):
            _post(eng, owner, "add_customer", {"name": name})
        for name, price in (("Steel Beam", "50.00"), ("Copper Wire", "28.00")):
            _post(eng, owner, "add_item", {"name": name, "price": price, "unit": "each", "kind": "stock",
                                           "valuation_method": "moving_average"})
        _post(eng, owner, "add_item", {"name": "Consulting", "price": "150.00", "unit": "hour", "kind": "service"})
        _post(eng, owner, "record_opening_stock",
              {"lines": [{"item": "Steel Beam", "warehouse": "Main Warehouse", "quantity": "10", "rate": "30.00"},
                         {"item": "Copper Wire", "warehouse": "Main Warehouse", "quantity": "10", "rate": "18.00"}]})
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


# ---------------------------------------------------------------- playing

def _card(eng, owner, action, fields) -> dict:
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    return card


def _approve(eng, owner, card) -> dict:
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _post(eng, owner, action, fields) -> dict:
    return _approve(eng, owner, _card(eng, owner, action, fields))


def _refused(eng, owner, action, fields) -> dict:
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "refusal", out
    return out


def _order(eng, owner, customer=ACME, **quantities) -> str:
    items = [{"item": name.replace("_", " "), "quantity": qty} for name, qty in quantities.items()]
    return _post(eng, owner, "create_sales_order", {"customer": customer, "items": items})["data"]["number"]


def _deliver(eng, owner, number, **quantities) -> str:
    fields: dict = {"order": number}
    if quantities:
        fields["items"] = [{"item": name.replace("_", " "), "quantity": qty} for name, qty in quantities.items()]
    return _post(eng, owner, "deliver_order", fields)["data"]["number"]


def _by_item(customer=ACME, **quantities) -> dict:
    return {"customer": customer,
            "items": [{"item": name.replace("_", " "), "quantity": qty} for name, qty in quantities.items()]}


def _warnings(card) -> list[str]:
    """The card's warnings, without the note that the same write was just posted."""
    return [w for w in card["warnings"] if not w.startswith("The same ")]


def _rows(card) -> list[list[str]]:
    return [[row["label"], row["value"]] for row in card["rows"]]


# ---------------------------------------------------------------- reading the books

def _on_hand(eng, item: str) -> tuple[Decimal, Decimal]:
    with eng.connect() as conn:
        item_id = conn.execute(select(m.item.c.id).where(m.item.c.name == item)).scalar_one()
        warehouse_id = conn.execute(select(st.warehouse.c.id).where(st.warehouse.c.name == "Main Warehouse")).scalar_one()
        head = stock.head(company_ctx(conn), item_id, warehouse_id)
        return D(head["qty"]), D(head["value"])


def _cost_of_goods_sold(eng) -> Decimal:
    entry, account = m.ledger_entry, m.account
    with eng.connect() as conn:
        rows = conn.execute(select(entry.c.debit, entry.c.credit).join(
            account, account.c.id == entry.c.account_id).where(
            account.c.account_type == "cost_of_goods_sold")).all()
    return sum((D(r.debit) - D(r.credit) for r in rows), D(0))


def _order_status(eng, number: str) -> str:
    with eng.connect() as conn:
        return conn.execute(select(sales_t.order.c.status).where(sales_t.order.c.number == number)).scalar_one()


# ---------------------------------------------------------------- the fault, and the warning

def test_an_invoice_by_item_after_the_delivery_moves_stock_and_cost_twice_and_the_card_says_so(books):
    eng, owner = books
    number = _order(eng, owner, Steel_Beam=4)
    assert number == ORDER
    _deliver(eng, owner, number)
    assert _on_hand(eng, "Steel Beam") == (D("6"), D("180.00"))
    assert _cost_of_goods_sold(eng) == D("120.00")

    card = _card(eng, owner, "create_invoice", _by_item(Steel_Beam=4))
    assert _warnings(card) == [_warning(ORDER, "4 Steel Beam")]
    assert card["action"] == "create_invoice"
    _approve(eng, owner, card)  # a warning only: the owner may sell the same item once more

    assert _on_hand(eng, "Steel Beam") == (D("2"), D("60.00"))
    assert _cost_of_goods_sold(eng) == D("240.00")
    assert _order_status(eng, number) == "delivered"  # and the order is still to be invoiced


def test_one_warning_names_each_order_and_only_the_goods_on_this_invoice(books):
    eng, owner = books
    first = _order(eng, owner, Steel_Beam=2, Copper_Wire=3, Consulting=1)
    _deliver(eng, owner, first)
    second = _order(eng, owner, Copper_Wire=1)
    _deliver(eng, owner, second)

    both = _card(eng, owner, "create_invoice", _by_item(Steel_Beam=1, Copper_Wire=1, Consulting=1))
    assert _warnings(both) == [_warning(first, "2 Steel Beam and 3 Copper Wire"),
                                _warning(second, "1 Copper Wire")]
    beam = _card(eng, owner, "create_invoice", _by_item(Steel_Beam=1))
    assert _warnings(beam) == [_warning(first, "2 Steel Beam")]


def test_no_warning_for_a_service_another_customer_or_goods_not_delivered(books):
    eng, owner = books
    number = _order(eng, owner, Steel_Beam=4, Consulting=2)
    assert _warnings(_card(eng, owner, "create_invoice", _by_item(Steel_Beam=1))) == []  # nothing delivered
    _deliver(eng, owner, number)

    assert _warnings(_card(eng, owner, "create_invoice", _by_item(Consulting=2))) == []
    assert _warnings(_card(eng, owner, "create_invoice", _by_item(Copper_Wire=1))) == []
    assert _warnings(_card(eng, owner, "create_invoice", _by_item("Hooli", Steel_Beam=1))) == []
    assert _warnings(_card(eng, owner, "create_invoice", _by_item(Steel_Beam=1))) == [
        _warning(number, "4 Steel Beam")]

    _post(eng, owner, "create_invoice", {"customer": ACME, "order": number})
    assert _warnings(_card(eng, owner, "create_invoice", _by_item(Steel_Beam=1))) == []


def test_a_cancelled_order_invoice_brings_the_warning_back(books):
    eng, owner = books
    number = _order(eng, owner, Steel_Beam=4)
    _deliver(eng, owner, number)
    billed = _post(eng, owner, "create_invoice", {"customer": ACME, "order": number})["data"]["number"]
    _post(eng, owner, "cancel_invoice", {"invoice": billed})
    assert _warnings(_card(eng, owner, "create_invoice", _by_item(Steel_Beam=1))) == [
        _warning(number, "4 Steel Beam")]


def test_a_draft_by_item_warns_and_so_does_its_submission(books):
    eng, owner = books
    number = _order(eng, owner, Steel_Beam=4)
    draft = _card(eng, owner, "create_invoice", {**_by_item(Steel_Beam=1), "submit": False})
    assert _warnings(draft) == []
    saved = _approve(eng, owner, draft)["data"]["number"]
    _deliver(eng, owner, number)

    again = _card(eng, owner, "create_invoice", {**_by_item(Steel_Beam=1), "submit": False})
    assert _warnings(again) == [_warning(number, "4 Steel Beam")]
    submit = _card(eng, owner, "submit_invoice", {"invoice": saved})
    assert _warnings(submit) == [_warning(number, "4 Steel Beam")]


def test_a_delivery_after_the_card_makes_a_fresh_card_that_warns(books):
    eng, owner = books
    number = _order(eng, owner, Steel_Beam=4)
    card = _card(eng, owner, "create_invoice", _by_item(Steel_Beam=1))
    assert _warnings(card) == []
    _deliver(eng, owner, number)

    out = door.approve(eng, card["card_id"], card["digest"], owner)
    assert out["kind"] == "card", out
    assert _warnings(out) == [_warning(number, "4 Steel Beam")]
    assert _on_hand(eng, "Steel Beam") == (D("6"), D("180.00"))


def test_an_invoice_by_item_in_another_currency_warns_too(books):
    eng, owner = books
    number = _order(eng, owner, Steel_Beam=4)
    _deliver(eng, owner, number)
    fields = {"customer": ACME, "currency": "EUR", "rate": "1.10",
              "items": [{"item": "Steel Beam", "quantity": 1, "rate": "45.00"}]}
    assert _warnings(_card(eng, owner, "create_invoice", fields)) == [
        _warning(number, "4 Steel Beam"),
        "This invoice is in EUR and has goods. ERPClaw cannot yet give a credit note, a discount or a write-off "
        "for an invoice in a foreign currency. You can cancel it only until the stock of one of its items moves "
        "again. Check the lines before you click Yes, go ahead."]


# ---------------------------------------------------------------- billing the order

def test_the_tool_takes_the_items_or_the_order_number(books):
    eng, owner = books
    tool = next(t for t in door.tools(eng, owner) if t["function"]["name"] == "create_invoice")
    schema = tool["function"]["parameters"]
    assert schema["required"] == ["customer"]
    assert schema["properties"]["items"]["minItems"] == 1
    assert "leave items out" in schema["properties"]["order"]["description"]
    assert "Leave out when order is given." in schema["properties"]["items"]["description"]
    assert "sales order" in tool["function"]["description"]

    number = _order(eng, owner, Steel_Beam=4)
    _deliver(eng, owner, number)
    for fields in ({"customer": ACME}, {"customer": ACME, "order": number,
                                        "items": [{"item": "Steel Beam", "quantity": 4}]}):
        out = _refused(eng, owner, "create_invoice", fields)
        assert "Give the items to invoice or the sales order to bill, one of the two." in out["text"], out


def test_billing_the_delivered_order_issues_nothing_again(books):
    eng, owner = books
    number = _order(eng, owner, Steel_Beam=4)
    _deliver(eng, owner, number)
    with eng.begin() as conn:  # the item's own price moves after the delivery; the order's price stands
        conn.execute(m.item.update().where(m.item.c.name == "Steel Beam").values(standard_rate=D("99.00")))

    card = _card(eng, owner, "create_invoice", {"customer": ACME, "order": number})
    rows = _rows(card)
    assert rows[:5] == [["Company", "Stark Manufacturing"], ["Customer", ACME],
                        ["Order", f"{number}: what has been delivered and not yet invoiced"],
                        DELIVERED_LINE,
                        ["Item", "4 x Steel Beam @ 50.00 = 200.00"]]
    assert ["Total", "200.00 USD"] in rows
    assert _warnings(card) == []
    assert [b["text"] for b in card["books"]] == [
        f"Accounts Receivable ({ACME}) +200.00", "Sales +200.00",
        "No cost of goods sold: the deliveries posted it."]
    posted = _approve(eng, owner, card)

    assert posted["data"]["total"] == "200.00"
    assert _on_hand(eng, "Steel Beam") == (D("6"), D("180.00"))
    assert _cost_of_goods_sold(eng) == D("120.00")
    assert _order_status(eng, number) == "completed"


def test_the_tool_says_where_to_name_an_orders_tax():
    offered = REGISTRY.contracts["create_invoice"].schema_hook({})
    assert offered["properties"]["order"]["description"].endswith("Name any tax in taxes.")


def test_an_order_of_services_says_nothing_about_stock(books):
    eng, owner = books
    number = _order(eng, owner, Consulting=2)
    _deliver(eng, owner, number)
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "order": number})
    assert "Stock" not in [label for label, _ in _rows(card)]
    assert ["Total", "300.00 USD"] in _rows(card)


def test_a_part_delivery_bills_only_what_is_delivered(books):
    eng, owner = books
    number = _order(eng, owner, Steel_Beam=5)
    _deliver(eng, owner, number, Steel_Beam=2)
    assert _warnings(_card(eng, owner, "create_invoice", _by_item(Steel_Beam=1))) == [
        _warning(number, "2 Steel Beam")]

    card = _card(eng, owner, "create_invoice", {"customer": ACME, "order": number})
    assert ["Item", "2 x Steel Beam @ 50.00 = 100.00"] in _rows(card)
    assert _approve(eng, owner, card)["data"]["total"] == "100.00"
    assert _order_status(eng, number) == "partly_delivered"
    assert _on_hand(eng, "Steel Beam") == (D("8"), D("240.00"))

    _deliver(eng, owner, number)
    assert _warnings(_card(eng, owner, "create_invoice", _by_item(Steel_Beam=1))) == [
        _warning(number, "3 Steel Beam")]
    assert _post(eng, owner, "create_invoice", {"customer": ACME, "order": number})["data"]["total"] == "150.00"
    assert _order_status(eng, number) == "completed"
    assert _on_hand(eng, "Steel Beam") == (D("5"), D("150.00"))
    assert _cost_of_goods_sold(eng) == D("150.00")


def test_goods_returned_after_delivery_are_not_billed(books):
    eng, owner = books
    number = _order(eng, owner, Steel_Beam=4)
    delivery = _deliver(eng, owner, number)
    _post(eng, owner, "record_sales_return", {"delivery": delivery, "items": [{"item": "Steel Beam", "quantity": 1}]})

    assert _warnings(_card(eng, owner, "create_invoice", _by_item(Steel_Beam=1))) == [
        _warning(number, "3 Steel Beam")]
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "order": number})
    assert ["Item", "3 x Steel Beam @ 50.00 = 150.00"] in _rows(card)

    _post(eng, owner, "record_sales_return", {"delivery": delivery, "everything": True})
    assert _warnings(_card(eng, owner, "create_invoice", _by_item(Steel_Beam=1))) == []
    out = _refused(eng, owner, "create_invoice", {"customer": ACME, "order": number})
    assert (out["code"], out["text"]) == ("nothing_to_invoice", _nothing_left(number))


def _nothing_left(number: str) -> str:
    return f"Nothing is left to invoice on {number}: what it delivered is already invoiced or has come back."


def test_an_order_with_nothing_to_bill_is_refused_in_plain_words(books):
    eng, owner = books
    number = _order(eng, owner, Steel_Beam=4)
    out = _refused(eng, owner, "create_invoice", {"customer": ACME, "order": number})
    assert (out["code"], out["text"]) == (
        "nothing_to_invoice", f"Nothing on {number} has been delivered yet, so there is nothing to invoice. "
                              "Deliver the order first.")
    _deliver(eng, owner, number)
    _post(eng, owner, "create_invoice", {"customer": ACME, "order": number})
    out = _refused(eng, owner, "create_invoice", {"customer": ACME, "order": number})
    assert (out["code"], out["text"]) == ("nothing_to_invoice", _nothing_left(number))


def test_another_customers_order_and_another_currency_are_refused(books):
    eng, owner = books
    number = _order(eng, owner, Steel_Beam=4)
    _deliver(eng, owner, number)
    out = _refused(eng, owner, "create_invoice", {"customer": "Hooli", "order": number})
    assert out["text"] == f"{number} is {ACME}'s order, not Hooli's."
    out = _refused(eng, owner, "create_invoice", {"customer": ACME, "order": number, "currency": "EUR",
                                                  "rate": "1.10"})
    assert out["code"] == "order_foreign"  # an order is always in the books currency


# ---------------------------------------------------------------- a second company

@pytest.mark.postgres_only("more than one company in one books file")
def test_an_order_of_another_company_neither_warns_nor_is_billed(engine):
    ours = Books(engine, "Ours Co")
    theirs = Books(ours.engine, "Theirs Co")
    for b, price in ((ours, "50.00"), (theirs, "70.00")):
        b.warehouse("Main", b.stock_account("1131", "Raw Materials"), default=True)
        b.customer(ACME)
        b.item("Steel Beam", price)
        b.receive("Steel Beam", "Main", "10", "30.00", date(2026, 1, 1))

    def propose(b, **fields):
        return approvals.propose(b.engine, REGISTRY.contracts["create_invoice"], fields, company_id=b.company)

    beam = [{"item": "Steel Beam", "quantity": 4}]
    _, order = theirs.run("create_sales_order", customer=ACME, items=beam)
    number = order.data["number"]
    theirs.run("deliver_order", order=number)

    assert propose(ours, customer=ACME, items=beam).card["warnings"] == []
    assert propose(theirs, customer=ACME, items=beam).card["warnings"] == [_warning(number, "4 Steel Beam")]
    with pytest.raises(Refusal, match=f"I can't find sales order '{number}'"):
        propose(ours, customer=ACME, order=number)

    _, mine = ours.run("create_sales_order", customer=ACME, items=beam)
    assert mine.data["number"] == number  # each company numbers its own orders
    ours.run("deliver_order", order=number)
    _, billed = ours.run("create_invoice", customer=ACME, order=number)
    assert billed.data["total"] == "200.00", billed.text
    assert propose(theirs, customer=ACME, items=beam).card["warnings"] == [_warning(number, "4 Steel Beam")]


# ---------------------------------------------------------------- goods delivered before a move

def test_goods_delivered_before_the_move_warn_until_the_order_is_billed(engine):
    b = Books(engine, "Moved Co")
    b.warehouse("Main", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer(ACME)
    b.item("Steel Beam", "50.00")
    b.receive("Steel Beam", "Main", "10", "30.00", date(2026, 1, 1))
    with b.engine.begin() as conn:  # an order brought from the old system, 3 of its 4 delivered there
        ctx = b.ctx(conn)
        lines = [(find_item(ctx, "Steel Beam"), D("4"))]
        priced, total = service.price_lines(ctx, lines)
        number = stock_sales.create_order(ctx, find_customer(ctx, ACME), priced, total, ctx.today, None,
                                          import_ref="OLD-7", pre_move=[D("3")])["number"]

    def propose(**fields):
        return approvals.propose(b.engine, REGISTRY.contracts["create_invoice"], fields, company_id=b.company)

    beam = [{"item": "Steel Beam", "quantity": 1}]
    assert propose(customer=ACME, items=beam).card["warnings"] == [_warning(number, "3 Steel Beam")]
    _, billed = b.run("create_invoice", customer=ACME, order=number)
    assert billed.data["total"] == "150.00", billed.text
    assert b.head("Steel Beam", "Main") == (D("10"), D("300.00"))
    assert propose(customer=ACME, items=beam).card["warnings"] == []
