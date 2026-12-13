"""A value the person leaves out becomes a default on the card, or the field is optional: no question first.

Each scenario starts from the demo books and goes through the door: the card, the approval, the posting and
the stored rows after it. Every default shows in filled_in with its field, its value and why; a bad value is
still refused.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import door, plugins
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_email import tables as email_tables
from erpclaw_sales import tables as sales_tables
from erpclaw_stock import service as stock
from erpclaw_stock import tables as stock_tables

SUPPLIER = "Copperline Metals"
FROM = "books@stark.example"
HOST = "smtp.stark.example"


def _today(engine) -> str:
    with engine.connect() as conn:
        return company_ctx(conn).today.isoformat()


def _card(engine, owner, action: str, fields: dict) -> dict:
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    return card


def _posted(engine, owner, card: dict) -> dict:
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _filled(card: dict) -> dict:
    return {entry["field"]: entry for entry in card["filled_in"]}


def _rows(card: dict) -> dict:
    return {row["label"]: row for row in card["rows"]}


def _refused(engine, owner, action: str, fields: dict) -> dict:
    refused = door.act(engine, action, fields, owner)
    assert refused["kind"] == "refusal", refused
    return refused


def _copper_wire_in_stock(engine) -> None:
    """Copper Wire of the demo books kept in stock in one warehouse, so a receipt or a count can name it."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Store", default=True)
        item = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Copper Wire")).scalar_one()
        stock.make_stock_item(ctx, item, "moving_average")


def test_goods_received_without_settlement_is_still_owed_or_paid_now(engine):
    """Tests 1 and 2: no settlement and no paid_from is still owed; paid_from without settlement is paid now.
    The settlement entry follows the date and warehouse entries. A settlement still owed that names a paying
    account, and a settlement that is neither, are still refused."""
    owner = door.person(engine)
    today = _today(engine)
    _copper_wire_in_stock(engine)
    _posted(engine, owner, _card(engine, owner, "add_supplier", {"name": SUPPLIER}))
    lines = [{"item": "Copper Wire", "quantity": "10", "rate": "5.00"}]

    owed = _card(engine, owner, "record_goods_received", {"supplier": SUPPLIER, "lines": lines})
    assert [entry["field"] for entry in owed["filled_in"]] == ["date", "warehouse", "settlement"]
    settlement = _filled(owed)["settlement"]
    assert (settlement["value"], settlement["why"]) == ("still_owed", "no_paid_from")
    assert settlement["text"].startswith("still_owed: you did not send settlement")
    assert _rows(owed)["Total"]["amounts"] == ["50.00"]
    assert _rows(owed)["Settlement"]["value"] == f"Owed to {SUPPLIER}"
    posted = _posted(engine, owner, owed)
    assert posted["data"]["posting_date"] == today
    assert [(line["account"], line["side"], line["amount"], line["party"])
            for line in posted["ledger"][0]["lines"]] == [
        ("1300", "debit", "50.00", None), ("2100", "credit", "50.00", SUPPLIER)]

    paid = _card(engine, owner, "record_goods_received",
                 {"supplier": SUPPLIER, "lines": lines, "paid_from": "Bank"})
    assert [entry["field"] for entry in paid["filled_in"]] == ["date", "warehouse", "settlement"]
    settlement = _filled(paid)["settlement"]
    assert (settlement["value"], settlement["why"]) == ("paid_now", "paid_from")
    assert settlement["text"].startswith("paid_now: you did not send settlement")
    assert _rows(paid)["Total"]["amounts"] == ["50.00"]
    assert _rows(paid)["Settlement"]["value"] == "Paid from Bank (1100)"
    posted = _posted(engine, owner, paid)
    assert [(line["account"], line["side"], line["amount"], line["party"])
            for line in posted["ledger"][0]["lines"]] == [
        ("1300", "debit", "50.00", None), ("1100", "credit", "50.00", None)]

    both = _refused(engine, owner, "record_goods_received",
                    {"supplier": SUPPLIER, "lines": lines, "settlement": "still_owed", "paid_from": "Bank"})
    assert both["code"] == "goods_received_settlement"
    neither = _refused(engine, owner, "record_goods_received",
                       {"supplier": SUPPLIER, "lines": lines, "settlement": "later"})
    assert neither["code"] == "goods_received_settlement"


def test_stock_item_without_valuation_uses_moving_average(engine):
    """Test 3: a stock item with no valuation method is valued at moving average, shown in filled_in and stored.
    A service item still refuses a valuation method, and a method that is not one still refuses."""
    owner = door.person(engine)
    card = _card(engine, owner, "add_item", {"name": "Brass Valve", "price": "12.00", "kind": "stock"})
    method = _filled(card)["valuation_method"]
    assert (method["value"], method["why"]) == ("moving_average", "standard")
    assert method["text"] == ("moving_average: you did not send valuation_method, and the standard value is "
                              "moving_average.")
    assert _rows(card)["Valuation method"]["value"] == "Moving average"
    assert set(_filled(card)) == {"unit", "valuation_method", "warehouse"}
    _posted(engine, owner, card)
    with engine.connect() as conn:
        stored = conn.execute(select(stock_tables.stock_item.c.method).join(
            m.item, m.item.c.id == stock_tables.stock_item.c.item_id).where(
            m.item.c.name == "Brass Valve")).scalar_one()
    assert stored == "moving_average"

    sent = _card(engine, owner, "add_item", {"name": "Steel Pin", "price": "1.00", "kind": "stock",
                                             "valuation_method": "fifo"})
    assert "valuation_method" not in _filled(sent)
    assert _rows(sent)["Valuation method"]["value"] == "FIFO"
    service = _refused(engine, owner, "add_item", {"name": "Fitting Visit", "price": "80.00", "kind": "service",
                                                   "valuation_method": "fifo"})
    assert service["code"] == "stock_fields_for_service"
    bad = _refused(engine, owner, "add_item", {"name": "Steel Nut", "price": "1.00", "kind": "stock",
                                               "valuation_method": "lifo"})
    assert (bad["code"], bad["field"]) == ("invalid_field", "valuation_method")


def test_tax_reversal_without_reason_gives_a_card(engine):
    """Test 4: a tax payment reversed with no reason gives a card with no reason row and nothing filled in for
    it, and posts the mirror."""
    owner = door.person(engine)
    _posted(engine, owner, _card(engine, owner, "add_tax_rate", {"name": "OH-ST-6", "kind": "sale", "rate": "6"}))
    payment = _posted(engine, owner, _card(engine, owner, "record_tax_payment",
                                           {"tax": "OH-ST-6", "amount": "240.00"}))
    number = payment["data"]["number"]

    card = _card(engine, owner, "reverse_tax_payment", {"payment": number})
    assert "Reason" not in _rows(card)
    assert set(_filled(card)) == {"date"}
    assert _rows(card)["Amount"]["amounts"] == ["240.00"]
    posted = _posted(engine, owner, card)
    assert sorted((line["side"], line["amount"]) for line in posted["ledger"][0]["lines"]) == [
        ("credit", "240.00"), ("debit", "240.00")]
    assert _refused(engine, owner, "reverse_tax_payment", {"payment": number})["code"] == "already_reversed"


def test_sales_order_without_delivery_date_uses_order_date(engine):
    """Test 5: an order of 100.00 with no delivery date is wanted on its order date, shown in filled_in, and the
    stored order keeps that same date."""
    owner = door.person(engine)
    today = _today(engine)
    card = _card(engine, owner, "create_sales_order", {
        "customer": "Acme Corporation", "items": [{"item": "Motor Housing Unit", "quantity": "1"}],
        "discount_amount": "20.00"})
    delivery = _filled(card)["delivery_date"]
    assert (delivery["value"], delivery["why"]) == (today, "order_date")
    assert delivery["text"] == f"{today}: you did not send delivery_date, so the order date is used."
    assert _rows(card)["Total"]["amounts"] == ["100.00"]
    posted = _posted(engine, owner, card)
    assert posted["data"]["total"] == "100.00"
    with engine.connect() as conn:
        order = conn.execute(select(sales_tables.order).where(
            sales_tables.order.c.number == posted["data"]["number"])).mappings().one()
    assert order["delivery_date"].isoformat() == order["posting_date"].isoformat() == today

    sent = _card(engine, owner, "create_sales_order", {
        "customer": "Acme Corporation", "items": [{"item": "Motor Housing Unit", "quantity": "1"}],
        "delivery_date": today})
    assert "delivery_date" not in _filled(sent)


def test_email_sender_with_host_and_from_only(engine):
    """Test 6: a sender with only its host and from address takes port 587 with starttls, the company name and
    the from address, each in filled_in, and stores them. The host and the from address stay required and are
    described; port 465 alone takes tls."""
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "email_folder")
    plugins.install_plugin(engine, "email")
    owner = door.person(engine)
    card = _card(engine, owner, "update_email_sender", {"smtp_host": HOST, "from_address": FROM})
    filled = _filled(card)
    assert {name: (entry["value"], entry["why"]) for name, entry in filled.items()} == {
        "port": ("587", "standard"), "security": ("starttls", "standard"),
        "display_name": ("Stark Manufacturing", "company_name"), "username": (FROM, "from_address")}
    lines = _rows(card)
    assert (lines["Port"]["value"], lines["Security"]["value"]) == ("587", "starttls")
    assert (lines["Display name"]["value"], lines["Username"]["value"]) == ("Stark Manufacturing", FROM)
    _posted(engine, owner, card)
    with engine.connect() as conn:
        row = conn.execute(select(email_tables.email_sender)).mappings().one()
    assert (row["smtp_host"], row["from_address"], row["port"], row["security"], row["display_name"],
            row["username"], row["reply_to"]) == (HOST, FROM, 587, "starttls", "Stark Manufacturing", FROM, None)

    implicit = _card(engine, owner, "update_email_sender", {"smtp_host": HOST, "from_address": FROM, "port": 465})
    assert (_filled(implicit)["security"]["value"], _filled(implicit)["security"]["why"]) == ("tls", "port")
    assert "port" not in _filled(implicit)
    missing = _refused(engine, owner, "update_email_sender", {"smtp_host": HOST})
    assert (missing["code"], missing["field"]) == ("invalid_field", "from_address")
    params = plugins.REGISTRY.contracts["update_email_sender"].tool_schema()["function"]["parameters"]
    assert sorted(params["required"]) == ["from_address", "smtp_host"]
    assert all(params["properties"][name].get("description") for name in params["properties"])


def test_cancel_without_date_still_uses_today(engine):
    """Test 7: a stock movement cancelled with no date is reversed today, shown in filled_in, as before."""
    owner = door.person(engine)
    today = _today(engine)
    _copper_wire_in_stock(engine)
    opening = _posted(engine, owner, _card(engine, owner, "record_opening_stock", {
        "lines": [{"item": "Copper Wire", "warehouse": "Main Store", "quantity": "10", "rate": "20.00"}]}))
    card = _card(engine, owner, "cancel_stock_movement", {"document": opening["data"]["number"]})
    date = _filled(card)["date"]
    assert (date["value"], date["why"]) == (today, "today")
    posted = _posted(engine, owner, card)
    assert sorted((line["side"], line["amount"]) for line in posted["ledger"][0]["lines"]) == [
        ("credit", "200.00"), ("debit", "200.00")]
