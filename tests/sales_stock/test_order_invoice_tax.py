"""An invoice made from a sales order takes its taxes by the rules of an invoice by item: the owner names them for the
whole order and, where an item differs, for that item. It posts what the same goods billed by item post, apart from
their stock and cost, which the deliveries posted.

With no tax named, in books that hold a live tax for sales, the card says that the invoice adds none, names the way
to add it, and asks for the owner's card also within a posting limit. A customer marked exempt is not warned.

Stark Manufacturing in USD: Steel Beam at 50.00 and Copper Wire at 28.00 are kept in stock (10 of each on hand,
received at 30.00 and 18.00), Consulting at 150.00 is a service.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.masters import find_customer, find_item
from erpclaw_core.plugins import REGISTRY, disable_plugin
from erpclaw_sales import service, stock_sales
from erpclaw_sales import tables as sales_t

from tests.sales_stock.sales_books import Books
from tests.sales_stock.test_bill_delivered_order import (ACME, _approve, _card, _cost_of_goods_sold,
                                                         _deliver, _on_hand, _order, _order_status, _post, _refused,
                                                         _rows, _warnings, books)  # noqa: F401 (the books fixture)
from tests.sales_stock.test_second_issue_asks import _invoices, _limit, _post_or_within, _within

D = Decimal
NO_TAX = "This invoice adds no tax. If tax is due, name it and ask for a new card."


def _tax(eng, owner, name: str = "VAT", kind: str = "sale", rate: str = "10", **more) -> None:
    _post(eng, owner, "add_tax_rate", {"name": name, "kind": kind, "rate": rate, **more})


def _exempt(eng, owner, exempt: bool, customer: str = ACME) -> None:
    _post(eng, owner, "set_customer_tax_exempt", {"customer": customer, "exempt": exempt})


def _delivered(eng, owner, **quantities) -> tuple[str, str]:
    number = _order(eng, owner, **quantities)
    return number, _deliver(eng, owner, number)


def _bill(number: str, **more) -> dict:
    return {"customer": ACME, "order": number, **more}


def test_an_orders_invoice_in_books_with_a_sales_tax_asks_within_the_limit_and_warns(books):
    eng, owner = books
    _tax(eng, owner)
    number, _ = _delivered(eng, owner, Steel_Beam=4)
    _limit(eng, owner)

    card = _card(eng, owner, "create_invoice", _bill(number))
    assert _warnings(card) == [NO_TAX]
    assert ["Total", "200.00 USD"] in _rows(card)
    assert _invoices(eng) == 0

    posted = _approve(eng, owner, card)  # the owner may bill it without tax all the same
    assert posted["data"]["total"] == "200.00"
    assert _on_hand(eng, "Steel Beam") == (D("6"), D("180.00"))


def _moved(eng, number: str) -> Decimal:
    """Debits less credits on one account."""
    entry, account = m.ledger_entry, m.account
    with eng.connect() as conn:
        rows = conn.execute(select(entry.c.debit, entry.c.credit).join(
            account, account.c.id == entry.c.account_id).where(account.c.number == number)).all()
    return sum((D(r.debit) - D(r.credit) for r in rows), D(0))


def _books_of_the_sale(eng) -> dict[str, Decimal]:
    """Receivable, sales and the tax owed."""
    return {name: _moved(eng, number) for name, number in (("receivable", "1200"), ("sales", "4100"),
                                                           ("tax", "2210"))}


def test_the_card_of_an_order_of_services_or_of_goods_and_services_says_the_same(books):
    eng, owner = books
    _tax(eng, owner)
    services, _ = _delivered(eng, owner, Consulting=2)
    mixed, _ = _delivered(eng, owner, Steel_Beam=4, Consulting=1)
    _limit(eng, owner)

    assert _warnings(_card(eng, owner, "create_invoice", _bill(services))) == [NO_TAX]
    assert _warnings(_card(eng, owner, "create_invoice", _bill(mixed))) == [NO_TAX]


def test_the_way_in_the_guide_bills_the_delivered_order_with_its_tax(books):
    """An order of 10 with 50.00 off, 4 delivered in two deliveries. Without a tax its invoice bills 180.00."""
    eng, owner = books
    _tax(eng, owner)
    number = _post_or_within(eng, owner, "create_sales_order", {
        "customer": ACME, "items": [{"item": "Steel Beam", "quantity": 10}],
        "discount_amount": "50.00"})["data"]["number"]
    for _ in range(2):
        _deliver(eng, owner, number, Steel_Beam=2)
    _limit(eng, owner)

    card = _card(eng, owner, "create_invoice", _bill(number))
    assert _warnings(card) == [NO_TAX]
    assert ["Total", "180.00 USD"] in _rows(card)

    billed = _within(eng, owner, "create_invoice", _bill(number, taxes=["VAT"]))  # no warning, so within the limit
    assert billed["data"]["total"] == "198.00"
    assert _books_of_the_sale(eng) == {"receivable": D("198.00"), "sales": D("-180.00"), "tax": D("-18.00")}
    assert _on_hand(eng, "Steel Beam") == (D("6"), D("180.00"))
    assert _cost_of_goods_sold(eng) == D("120.00")
    assert _order_status(eng, number) == "partly_delivered"


@pytest.mark.parametrize("tax", [{"kind": "both"}, {"rate": "0"}, {"price_included": True}])
def test_every_kind_of_live_sales_tax_warns_and_an_exempt_customer_is_not(books, tax):
    eng, owner = books
    _tax(eng, owner, **tax)
    number, _ = _delivered(eng, owner, Steel_Beam=4)
    _limit(eng, owner)
    assert _warnings(_card(eng, owner, "create_invoice", _bill(number))) == [NO_TAX]
    _exempt(eng, owner, True)
    billed = _within(eng, owner, "create_invoice", _bill(number))
    assert billed["data"]["total"] == "200.00"


def test_a_fixed_tax_warns_and_an_exempt_customer_is_not(books):
    eng, owner = books
    _post(eng, owner, "add_tax_rate", {"name": "Levy", "kind": "sale", "fixed": "2.00"})
    number, _ = _delivered(eng, owner, Steel_Beam=4)
    _limit(eng, owner)
    assert _warnings(_card(eng, owner, "create_invoice", _bill(number))) == [NO_TAX]
    _exempt(eng, owner, True)
    _within(eng, owner, "create_invoice", _bill(number))


def test_an_exemption_cleared_after_the_order_warns_and_one_set_after_the_card_renews_it(books):
    eng, owner = books
    _tax(eng, owner)
    number, _ = _delivered(eng, owner, Steel_Beam=4)
    card = _card(eng, owner, "create_invoice", _bill(number))
    assert _warnings(card) == [NO_TAX]
    _exempt(eng, owner, True)

    again = door.approve(eng, card["card_id"], card["digest"], owner)
    assert again["kind"] == "card", again
    assert _warnings(again) == []
    assert _invoices(eng) == 0


@pytest.mark.parametrize("books_hold", ["no tax", "a purchase tax", "a tax that has ended"])
def test_books_with_no_live_sales_tax_are_as_before(books, books_hold):
    eng, owner = books
    if books_hold == "a purchase tax":
        _tax(eng, owner, kind="purchase")
    if books_hold == "a tax that has ended":
        _tax(eng, owner)
        _post(eng, owner, "change_tax_rate", {"tax": "VAT", "end": "2026-10-31"})
    number, _ = _delivered(eng, owner, Steel_Beam=4)
    _limit(eng, owner)
    billed = _within(eng, owner, "create_invoice", _bill(number))
    assert billed["data"]["total"] == "200.00"


def test_asking_to_ignore_the_tax_still_warns(books):
    eng, owner = books
    _tax(eng, owner)
    number, _ = _delivered(eng, owner, Steel_Beam=4)
    _limit(eng, owner)
    assert _warnings(_card(eng, owner, "create_invoice", _bill(number, no_tax=True))) == [NO_TAX]


@pytest.mark.postgres_only("more than one company in one books file")
def test_a_second_companys_tax_does_not_count(engine):
    ours = Books(engine, "Ours Co")
    theirs = Books(ours.engine, "Theirs Co")
    for b in (ours, theirs):
        b.warehouse("Main", b.stock_account("1131", "Raw Materials"), default=True)
        b.customer(ACME)
        b.item("Steel Beam", "50.00")
        b.receive("Steel Beam", "Main", "10", "30.00", date(2026, 1, 1))
    theirs.run("add_tax_rate", name="VAT", kind="sale", rate="10")

    cards = []
    for b in (ours, theirs):
        _, order = b.run("create_sales_order", customer=ACME, items=[{"item": "Steel Beam", "quantity": 4}])
        b.run("deliver_order", order=order.data["number"])
        cards.append(approvals.propose(b.engine, REGISTRY.contracts["create_invoice"],
                                       {"customer": ACME, "order": order.data["number"]}, company_id=b.company).card)
    assert [card["warnings"] for card in cards] == [[], [NO_TAX]]


def test_goods_delivered_before_the_move_get_the_same_warning(engine):
    b = Books(engine, "Moved Co")
    b.warehouse("Main", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer(ACME)
    b.item("Steel Beam", "50.00")
    b.receive("Steel Beam", "Main", "10", "30.00", date(2026, 1, 1))
    b.run("add_tax_rate", name="VAT", kind="sale", rate="10")
    with b.engine.begin() as conn:  # an order brought from the old system, 3 of its 4 delivered there
        ctx = b.ctx(conn)
        priced, total = service.price_lines(ctx, [(find_item(ctx, "Steel Beam"), D("4"))])
        number = stock_sales.create_order(ctx, find_customer(ctx, ACME), priced, total, ctx.today, None,
                                          import_ref="OLD-7", pre_move=[D("3")])["number"]

    out = approvals.propose(b.engine, REGISTRY.contracts["create_invoice"], {"customer": ACME, "order": number},
                            company_id=b.company)
    assert out.card["warnings"] == [NO_TAX]


# ---------------------------------------------------------------- the same figures as an invoice by item

RATES = {"VAT": {"rate": "10"}, "Service Tax": {"rate": "5"}, "Levy": {"fixed": "2.00"},
         "Included": {"rate": "20", "price_included": True}, "Zero": {"rate": "0"}}
SHOWN = ("Item", "Net", "Discount", "Untaxed", "Tax", "Total", "Date", "Due")


def _rates(eng, owner, *names: str) -> None:
    for name in names:
        _post(eng, owner, "add_tax_rate", {"name": name, "kind": "sale", **RATES[name]})


def _items(*lines) -> list[dict]:
    return [{"item": item, "quantity": qty, **({"taxes": taxes} if taxes else {})} for item, qty, taxes in lines]


def _stored(eng, number: str) -> dict:
    """What the books hold of one invoice, apart from its stock and cost: its money, its posting by account, and its
    tax by line and by tax."""
    invoice, posting, entry, account = sales_t.invoice, m.posting, m.ledger_entry, m.account
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        row = conn.execute(select(invoice).where(invoice.c.number == number)).mappings().one()
        legs = conn.execute(select(account.c.number, entry.c.debit, entry.c.credit).select_from(entry).join(
            posting, posting.c.id == entry.c.posting_id).join(account, account.c.id == entry.c.account_id).where(
            posting.c.voucher_type == "sales_invoice", posting.c.voucher_id == row["id"],
            func.coalesce(account.c.account_type, "").not_in(("stock", "cost_of_goods_sold")))).all()
        tax = service.read_stored_tax(ctx, "sales_invoice", row["id"], row["total"])
    return {"total": D(row["total"]), "discount": D(row["discount_amount"] or 0), "date": row["posting_date"],
            "posting": sorted((r.number, D(r.debit), D(r.credit)) for r in legs),
            "lines": None if tax is None else {
                n: (line.base, [(x["name"], x["base"], x["amount"]) for x in line.taxes])
                for n, line in tax.by_no.items()},
            "taxes": None if tax is None else [(x["name"], x["base"], x["amount"]) for x in tax.by_tax]}


def _shown(card: dict, customer: str) -> tuple[list, list]:
    """The card's money rows and its books rows without the stock and cost ones, the customer's name aside."""
    books_rows = [b["text"].replace(customer, "them") for b in card["books"]
                  if not re.search(r"\(\d{4}\)|^No cost of goods sold", b["text"])]
    return [row for row in _rows(card) if row[0] in SHOWN], books_rows


def _same_as_by_item(eng, owner, order_fields: dict, by_item: dict) -> str:
    """Bill the order and, to another customer with no order, the same goods by item: the cards and the books agree.
    The order's invoice moves no stock and no cost. Returns the total."""
    held = {name: _on_hand(eng, name) for name in ("Steel Beam", "Copper Wire")}
    cost = _cost_of_goods_sold(eng)
    card = _card(eng, owner, "create_invoice", order_fields)
    assert _warnings(card) == []
    number = _approve(eng, owner, card)["data"]["number"]
    assert {name: _on_hand(eng, name) for name in held} == held
    assert _cost_of_goods_sold(eng) == cost

    other = _card(eng, owner, "create_invoice", {"customer": "Hooli", **by_item})
    assert _shown(card, ACME) == _shown(other, "Hooli")
    twin = _approve(eng, owner, other)["data"]["number"]
    assert _stored(eng, number) == _stored(eng, twin)
    return str(_stored(eng, number)["total"])


BEAMS = {"Steel_Beam": 4}


@pytest.mark.parametrize("names, total", [
    (["VAT"], "220.00"), (["Levy"], "208.00"), (["Included"], "200.00"), (["Zero"], "200.00"),
    (["VAT", "Levy"], "228.00")], ids=["percent", "fixed", "price-included", "zero", "two-on-one-line"])
def test_each_kind_of_tax_bills_as_by_item(books, names, total):
    eng, owner = books
    _rates(eng, owner, *names)
    number, _ = _delivered(eng, owner, **BEAMS)
    assert _same_as_by_item(eng, owner, _bill(number, taxes=names),
                            {"items": _items(("Steel Beam", 4, names))}) == total


@pytest.mark.parametrize("given, share, tax, total", [
    ({"discount_percent": "10"}, "28.40", "VAT", "281.16"),
    ({"discount_amount": "15.00"}, "15.00", "VAT", "295.90"),
    ({"discount_percent": "10"}, "28.40", "Included", "255.60"),
    ({"discount_amount": "15.00"}, "15.00", "Levy", "283.00")],
    ids=["percent-off", "money-off", "percent-off-included", "money-off-fixed"])
def test_the_orders_discount_is_taken_off_before_the_tax_as_by_item(books, given, share, tax, total):
    eng, owner = books
    _rates(eng, owner, tax)
    number = _post(eng, owner, "create_sales_order", {
        "customer": ACME, "items": _items(("Steel Beam", 4, None), ("Copper Wire", 3, None)),
        **given})["data"]["number"]
    _deliver(eng, owner, number)
    assert _same_as_by_item(
        eng, owner, _bill(number, taxes=[tax]),
        {"items": _items(("Steel Beam", 4, [tax]), ("Copper Wire", 3, [tax])), "discount_amount": share}) == total


def test_a_discount_stated_on_the_orders_invoice_is_taxed_as_by_item(books):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number, _ = _delivered(eng, owner, **BEAMS)
    assert _same_as_by_item(
        eng, owner, _bill(number, taxes=["VAT"], discount_percent="10"),
        {"items": _items(("Steel Beam", 4, ["VAT"])), "discount_percent": "10"}) == "198.00"


def test_a_part_delivery_and_the_second_one_bill_as_by_item(books):
    """3 Copper Wire with 10.00 off: the first invoice takes 3.33 of it, the second the other 6.67."""
    eng, owner = books
    _rates(eng, owner, "Included")
    number = _post(eng, owner, "create_sales_order", {
        "customer": ACME, "items": _items(("Copper Wire", 3, None)), "discount_amount": "10.00"})["data"]["number"]
    for qty, share, total in ((1, "3.33", "24.67"), (2, "6.67", "49.33")):
        _deliver(eng, owner, number, Copper_Wire=qty)
        assert _same_as_by_item(
            eng, owner, _bill(number, taxes=["Included"]),
            {"items": _items(("Copper Wire", qty, ["Included"])), "discount_amount": share}) == total
    assert _order_status(eng, number) == "completed"


def test_single_items_take_their_own_taxes_or_none(books):
    """Goods and a service: VAT for the order, the service's own two taxes, and no tax on the wire."""
    eng, owner = books
    _rates(eng, owner, "VAT", "Service Tax", "Levy")
    number, _ = _delivered(eng, owner, Steel_Beam=2, Copper_Wire=1, Consulting=2)
    fields = _bill(number, taxes=["VAT"], item_taxes=[{"item": "consulting", "taxes": ["Service Tax", "Levy"]},
                                                      {"item": "Copper Wire", "taxes": []}])
    assert _same_as_by_item(eng, owner, fields, {"items": _items(
        ("Steel Beam", 2, ["VAT"]), ("Copper Wire", 1, None), ("Consulting", 2, ["Service Tax", "Levy"]))}) == "457.00"


def test_a_tax_for_one_item_only_is_a_named_tax(books):
    eng, owner = books
    _rates(eng, owner, "Service Tax")
    number, _ = _delivered(eng, owner, Steel_Beam=2, Consulting=2)
    _limit(eng, owner, "1000.00")
    # the Steel Beam has no tax, and the Consulting line has one: the invoice asks, also within the limit
    card = _card(eng, owner, "create_invoice",
                 _bill(number, item_taxes=[{"item": "Consulting", "taxes": ["Service Tax"]}]))
    assert _warnings(card) == ["No tax on Steel Beam (line 1). If tax is due, name it and ask for a new card."]
    assert _invoices(eng) == 0
    assert _approve(eng, owner, card)["data"]["total"] == "415.00"


def test_the_posting_limit_counts_the_tax(books):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number, _ = _delivered(eng, owner, **BEAMS)
    _limit(eng, owner, "210.00")
    card = _card(eng, owner, "create_invoice", _bill(number, taxes=["VAT"]))  # 200.00 before the tax
    assert _warnings(card) == []
    assert _invoices(eng) == 0


def test_the_tax_is_the_one_of_the_invoices_date(books, monkeypatch):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number, _ = _delivered(eng, owner, **BEAMS)
    _post(eng, owner, "change_tax_rate", {"tax": "VAT", "rate": "15", "start": "2026-11-18"})
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-20")
    assert _same_as_by_item(eng, owner, _bill(number, taxes=["VAT"]),
                            {"items": _items(("Steel Beam", 4, ["VAT"]))}) == "230.00"


@pytest.mark.parametrize("more", [{"taxes": ["VAT"]},
                                  {"item_taxes": [{"item": "Steel Beam", "taxes": ["VAT"]}]}])
def test_an_exempt_customer_and_an_ignored_tax_add_none(books, more):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number, _ = _delivered(eng, owner, **BEAMS)
    _limit(eng, owner, "210.00")  # between the total without the tax and with it

    ignored = _card(eng, owner, "create_invoice", _bill(number, no_tax=True, **more))
    assert _warnings(ignored) == [NO_TAX]  # no tax is added, so the owner is still asked
    assert ["Total", "200.00 USD"] in _rows(ignored)

    card = _card(eng, owner, "create_invoice", _bill(number, **more))
    assert ["Total", "220.00 USD"] in _rows(card)
    _exempt(eng, owner, True)
    again = door.approve(eng, card["card_id"], card["digest"], owner)
    assert again["kind"] == "card", again
    # the customer is exempt, so the tax is left out, and the card says so: the owner is asked
    assert _warnings(again) == [f"{ACME} is exempt: VAT left out. To charge it, clear the exemption first."]
    assert ["Total", "200.00 USD"] in _rows(again)
    assert _approve(eng, owner, again)["data"]["total"] == "200.00"


def test_a_tax_named_only_for_an_item_not_on_this_invoice_still_warns(books):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number = _order(eng, owner, Steel_Beam=4, Copper_Wire=1)
    _deliver(eng, owner, number, Steel_Beam=4)
    card = _card(eng, owner, "create_invoice",
                 _bill(number, item_taxes=[{"item": "Copper Wire", "taxes": ["VAT"]}]))
    assert _warnings(card) == [NO_TAX]
    assert ["Total", "200.00 USD"] in _rows(card)


# ---------------------------------------------------------------- what is refused

def test_an_item_that_is_not_on_the_order_is_refused(books):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number, _ = _delivered(eng, owner, **BEAMS)
    out = _refused(eng, owner, "create_invoice",
                   _bill(number, item_taxes=[{"item": "Copper Wire", "taxes": ["VAT"]}]))
    assert (out["code"], out["text"]) == ("item_not_on_order", f"Copper Wire is not on {number}.")
    out = _refused(eng, owner, "create_invoice", _bill(number, item_taxes=[{"item": "Gold", "taxes": ["VAT"]}]))
    assert out["code"] == "item_unknown", out
    out = _refused(eng, owner, "create_invoice", _bill(number, item_taxes=[
        {"item": "Steel Beam", "taxes": ["VAT"]}, {"item": "steel beam", "taxes": []}]))
    assert (out["code"], out["text"]) == (
        "item_taxes_twice", "The taxes of Steel Beam are given twice. Name each item once.")
    assert _invoices(eng) == 0


@pytest.mark.parametrize("name, code", [("Moon Tax", "tax_unknown"), ("Input", "tax_not_for_sale")])
def test_a_wrong_tax_name_is_refused_as_by_item(books, name, code):
    eng, owner = books
    _rates(eng, owner, "VAT")
    _tax(eng, owner, name="Input", kind="purchase")
    number, _ = _delivered(eng, owner, **BEAMS)
    mine = _refused(eng, owner, "create_invoice", _bill(number, taxes=[name]))
    theirs = _refused(eng, owner, "create_invoice", {"customer": "Hooli", "items": _items(("Steel Beam", 1, [name]))})
    assert mine["code"] == code, mine
    assert (mine["text"], mine["code"]) == (theirs["text"], theirs["code"])


@pytest.mark.parametrize("more", [{"taxes": ["VAT"]},
                                  {"item_taxes": [{"item": "Steel Beam", "taxes": ["VAT"]}]}])
def test_an_invoice_by_item_keeps_its_taxes_on_the_lines(books, more):
    eng, owner = books
    _rates(eng, owner, "VAT")
    out = _refused(eng, owner, "create_invoice",
                   {"customer": ACME, "items": _items(("Steel Beam", 1, None)), **more})
    assert "Name the taxes on each item." in out["text"], out


def test_the_tool_offers_the_orders_taxes_and_an_invoice_by_item_is_stored_as_before():
    contract = REGISTRY.contracts["create_invoice"]
    offered = contract.tool_schema()["function"]["parameters"]
    assert offered["required"] == ["customer"]
    assert offered["properties"]["taxes"]["type"] == "array"
    assert set(offered["properties"]["item_taxes"]["items"]["required"]) == {"item", "taxes"}
    dumped = contract.input_model.model_validate(
        {"customer": ACME, "items": _items(("Steel Beam", 1, None))}).model_dump(mode="json")
    assert "taxes" not in dumped and "item_taxes" not in dumped


# ---------------------------------------------------------------- after the invoice

def _vat_owed(eng, owner) -> tuple[str, str, str]:
    out = door.act(eng, "get_report", {"report": "sales_tax", "period": {
        "kind": "from_to", "start": "2026-11-01", "end": "2026-11-30"}}, owner)
    assert out["kind"] == "read", out
    row = next(r for r in out["data"]["rows"] if r["tax"] == "VAT")
    return row["base"], row["collected"], row["owed"]


def test_a_credit_note_in_part_a_discount_and_the_tax_report_treat_it_as_any_taxed_invoice(books):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number, _ = _delivered(eng, owner, **BEAMS)
    invoice = _post(eng, owner, "create_invoice", _bill(number, taxes=["VAT"]))["data"]["number"]
    assert _vat_owed(eng, owner) == ("200.00", "20.00", "20.00")

    credit = _post(eng, owner, "create_credit_note",
                   {"invoice": invoice, "items": [{"item": "Steel Beam", "quantity": 1}]})
    assert credit["data"]["total"] == "55.00"
    assert _books_of_the_sale(eng)["receivable"] == D("165.00")
    assert _moved(eng, "2210") == D("-15.00")
    assert _vat_owed(eng, owner) == ("150.00", "15.00", "15.00")
    assert _on_hand(eng, "Steel Beam") == (D("7"), D("210.00"))
    assert _cost_of_goods_sold(eng) == D("90.00")

    _post(eng, owner, "apply_invoice_discount", {"invoice": invoice, "amount": "5.00"})
    assert _books_of_the_sale(eng)["receivable"] == D("160.00")
    assert _vat_owed(eng, owner) == ("150.00", "15.00", "15.00")


# ---------------------------------------------------------------- a second company

@pytest.mark.postgres_only("more than one company in one books file")
def test_each_company_bills_its_order_with_its_own_tax(engine):
    ours = Books(engine, "Ours Co")
    theirs = Books(ours.engine, "Theirs Co")
    orders = []
    for b, rate in ((ours, "5"), (theirs, "10")):
        b.warehouse("Main", b.stock_account("1131", "Raw Materials"), default=True)
        b.customer(ACME)
        b.item("Steel Beam", "50.00")
        b.receive("Steel Beam", "Main", "10", "30.00", date(2026, 1, 1))
        b.run("add_tax_rate", name="VAT", kind="sale", rate=rate)
        _, order = b.run("create_sales_order", customer=ACME, items=[{"item": "Steel Beam", "quantity": 4}])
        orders.append(order.data["number"])
        b.run("deliver_order", order=orders[-1])
    theirs.run("add_tax_rate", name="Levy", kind="sale", fixed="2.00")

    with pytest.raises(Refusal) as refused:
        approvals.propose(ours.engine, REGISTRY.contracts["create_invoice"],
                          {"customer": ACME, "order": orders[0], "taxes": ["Levy"]}, company_id=ours.company)
    assert refused.value.code == "tax_unknown"
    totals = [b.run("create_invoice", customer=ACME, order=number, taxes=["VAT"])[1].data["total"]
              for b, number in zip((ours, theirs), orders)]
    assert totals == ["210.00", "220.00"]


# ---------------------------------------------------------------- a blank name and a name no line uses

BLANK = "A tax name is blank. Name the tax, or give an empty list for none."


def _nothing_posted(eng) -> None:
    assert _invoices(eng) == 0
    assert _books_of_the_sale(eng) == {"receivable": D("0"), "sales": D("0"), "tax": D("0")}


@pytest.mark.parametrize("names", [[""], ["   "], ["\t"], ["VAT", ""], [" ", "VAT"]],
                         ids=["empty", "spaces", "tab", "beside-a-name", "before-a-name"])
def test_a_blank_tax_name_on_a_single_item_is_refused(books, names):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number, _ = _delivered(eng, owner, **BEAMS)
    _limit(eng, owner)
    out = _refused(eng, owner, "create_invoice",
                   _bill(number, taxes=["VAT"], item_taxes=[{"item": "Steel Beam", "taxes": names}]))
    assert (out["code"], out["field"]) == ("invalid_field", "item_taxes.0.taxes"), out
    assert out["text"] == f"item_taxes.0.taxes: Value error, {BLANK}", out
    _nothing_posted(eng)


def test_an_empty_list_still_means_no_tax_for_that_item(books):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number, _ = _delivered(eng, owner, Steel_Beam=4, Consulting=1)
    _limit(eng, owner)
    billed = _within(eng, owner, "create_invoice",
                     _bill(number, taxes=["VAT"], item_taxes=[{"item": "Steel Beam", "taxes": []}]))
    assert billed["data"]["total"] == "365.00"
    assert _books_of_the_sale(eng) == {"receivable": D("365.00"), "sales": D("-350.00"), "tax": D("-15.00")}


def _beams_of_an_order_with_wire_to_come(eng, owner) -> str:
    number = _order(eng, owner, Steel_Beam=4, Copper_Wire=1)
    _deliver(eng, owner, number, Steel_Beam=4)
    return number


@pytest.mark.parametrize("more", [
    {"item_taxes": [{"item": "Copper Wire", "taxes": ["Moon Tax"]}]},
    {"taxes": ["VAT"], "item_taxes": [{"item": "Copper Wire", "taxes": ["VAT", "Moon Tax"]}]},
    {"taxes": ["Moon Tax"], "item_taxes": [{"item": "Steel Beam", "taxes": ["VAT"]}]},
    {"taxes": ["Moon Tax"], "item_taxes": [{"item": "Steel Beam", "taxes": []}]}],
    ids=["item-not-billed", "beside-a-known-one", "orders-own-replaced", "orders-own-replaced-by-none"])
def test_an_unknown_tax_name_that_no_line_uses_is_refused(books, more):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number = _beams_of_an_order_with_wire_to_come(eng, owner)
    _limit(eng, owner)
    mine = _refused(eng, owner, "create_invoice", _bill(number, **more))
    theirs = _refused(eng, owner, "create_invoice",
                      {"customer": "Hooli", "items": _items(("Steel Beam", 1, ["Moon Tax"]))})
    assert mine["code"] == "tax_unknown", mine
    assert (mine["text"], mine["choices"]) == (theirs["text"], theirs["choices"])
    _nothing_posted(eng)


@pytest.mark.parametrize("name", ["VAT", "Input", "Old"], ids=["for-sales", "for-purchases", "ended"])
def test_a_known_tax_name_that_no_line_uses_still_posts(books, name):
    eng, owner = books
    _rates(eng, owner, "VAT")
    _tax(eng, owner, name="Input", kind="purchase")
    _tax(eng, owner, name="Old", end="2026-10-31")
    number = _beams_of_an_order_with_wire_to_come(eng, owner)
    _limit(eng, owner)
    billed = _within(eng, owner, "create_invoice",
                     _bill(number, taxes=["VAT"], item_taxes=[{"item": "Copper Wire", "taxes": [name]}]))
    assert billed["data"]["total"] == "220.00"
    assert _books_of_the_sale(eng) == {"receivable": D("220.00"), "sales": D("-200.00"), "tax": D("-20.00")}


def test_an_unused_name_changes_nothing_for_an_exempt_customer_or_an_ignored_tax(books):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number = _beams_of_an_order_with_wire_to_come(eng, owner)
    fields = _bill(number, item_taxes=[{"item": "Copper Wire", "taxes": ["Moon Tax"]}])
    _limit(eng, owner)

    ignored = _card(eng, owner, "create_invoice", {**fields, "no_tax": True})
    assert _warnings(ignored) == [NO_TAX]
    assert ["Total", "200.00 USD"] in _rows(ignored)
    _exempt(eng, owner, True)
    billed = _within(eng, owner, "create_invoice", fields)
    assert billed["data"]["total"] == "200.00"


def test_an_unused_name_that_names_nothing_gets_the_words_of_one_on_a_line(books):
    eng, owner = books
    _rates(eng, owner, "VAT")
    number = _beams_of_an_order_with_wire_to_come(eng, owner)
    _limit(eng, owner)
    mine = _refused(eng, owner, "create_invoice",
                    _bill(number, item_taxes=[{"item": "Copper Wire", "taxes": ["---"]}]))
    theirs = _refused(eng, owner, "create_invoice",
                      {"customer": "Hooli", "items": _items(("Steel Beam", 1, ["---"]))})
    assert (mine["code"], mine["text"]) == (theirs["code"], theirs["text"]) == ("tax_missing", "Which tax?")
    _nothing_posted(eng)


def test_with_the_tax_app_off_an_unused_name_posts_as_before(books):
    eng, owner = books
    number = _beams_of_an_order_with_wire_to_come(eng, owner)
    with eng.begin() as conn:
        disable_plugin(conn, "tax")
    _limit(eng, owner)
    billed = _within(eng, owner, "create_invoice",
                     _bill(number, item_taxes=[{"item": "Copper Wire", "taxes": ["VAT"]}]))
    assert billed["data"]["total"] == "200.00"
