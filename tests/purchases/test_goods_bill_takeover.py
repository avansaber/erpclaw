"""A bill that takes over a delivery without an order names the goods of that delivery.

With goods_received, a bill line is an item with a quantity (its rate, when
not sent, is the rate of the delivery), an amount without an account, or an
account with an amount as before. A line with goods is kept on the stock
account the delivery went into and posts nothing: the delivery posted the
goods, the bill posts only its tax. The sum before tax must equal what the
delivery still owes. A normal bill still refuses the stock account, and a
landed cost is never offered a line of such a bill, and such a bill is never
covered with an order nor credited. An account name on a bill line is looked
for among the expense accounts first.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from bookdiff import changes, snapshot

from erpclaw_core import accounts, door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_purchases import tables as bill_tables
from erpclaw_stock import service as stock

WARNING = "This bill cannot be cancelled later. Compare it with the supplier's paper first."


def _company(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def _books(engine, supplier: str, items: list[str]) -> str:
    cid = _company(engine)
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=cid)
        stock.create_warehouse(ctx, "Main Warehouse", None, default=True)
        for name in items:
            iid = new_id()
            conn.execute(m.item.insert().values(id=iid, company_id=cid, name=name, unit="unit",
                                                standard_rate="1.00"))
            stock.make_stock_item(company_ctx(conn, company_id=cid), iid, "moving_average", None)
        conn.execute(m.party.insert().values(id=new_id(), company_id=cid, kind="supplier", name=supplier))
    return cid


def _yes(engine, card, owner):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _tax(engine, owner, name, kind):
    _yes(engine, door.act(engine, "add_tax_rate", {"name": name, "kind": kind, "rate": "20"}, owner), owner)


def _receive(engine, owner, supplier, lines, day, **settle):
    card = door.act(engine, "record_goods_received", {
        "supplier": supplier, "lines": lines, "date": day, "settlement": "still_owed", **settle}, owner)
    return card, _yes(engine, card, owner)["data"]["number"]


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _bill_lines(engine, cid, number):
    bill, line = bill_tables.purchase_bill, bill_tables.purchase_bill_line
    with engine.connect() as conn:
        return [(r.number, r.amount, r.note, r.item_id) for r in conn.execute(
            select(m.account.c.number, line.c.amount, line.c.note, line.c.item_id)
            .join(bill, bill.c.id == line.c.bill_id).join(m.account, m.account.c.id == line.c.account_id)
            .where(bill.c.company_id == cid, bill.c.number == number).order_by(line.c.line_no))]


def test_bill_with_vat_for_goods_of_a_delivery_without_an_order(engine):
    owner = door.person(engine)
    supplier = "Fellside Trading Ltd"
    cid = _books(engine, supplier, ["Wool Throw"])
    _tax(engine, owner, "Output VAT", "sale")
    _tax(engine, owner, "VAT 20%", "purchase")
    _yes(engine, door.act(engine, "record_bill", {
        "supplier": supplier, "lines": [{"account": "Electricity", "amount": "1616.40"}],
        "date": "2026-10-10"}, owner), owner)
    for day in ("2026-10-12", "2026-10-13"):
        _yes(engine, door.act(engine, "record_goods_received", {
            "supplier": supplier, "lines": [{"item": "Wool Throw", "quantity": "1", "rate": "21.00"}],
            "date": day, "settlement": "paid_now", "paid_from": "Bank"}, owner), owner)

    card, number = _receive(engine, owner, supplier,
                            [{"item": "Wool Throw", "quantity": "12", "rate": "21.00"}], "2026-10-20")
    assert number == "GR-2026-00003"
    rows = _rows(card)
    assert rows["Wool Throw"]["amounts"][:2] == ["21.00", "252.00"]
    assert rows["Total"]["amounts"] == ["252.00"]
    owed = next(row for row in card["rows"] if row["label"].startswith("Total owed"))
    assert owed["amounts"] == ["1868.40"]

    line = {"item": "Wool Throw", "quantity": "12", "rate": "21.00", "taxes": ["VAT 20%"]}
    refused = door.act(engine, "record_bill", {"supplier": supplier, "lines": [line], "date": "2026-10-21"}, owner)
    assert refused["code"] == "goods_line_no_order", refused
    assert "GR-2026-00003 brought goods, and 252.00 is still owed on it." in refused["text"]
    assert "Send goods_received GR-2026-00003." in refused["text"]

    refused = door.act(engine, "record_bill", {
        "supplier": supplier, "lines": [{**line, "quantity": "11"}], "date": "2026-10-21",
        "goods_received": "GR-2026-00003"}, owner)
    assert refused["code"] == "bill_differs_from_receipt", refused
    assert refused["text"] == "GR-2026-00003 is owed at 252.00; this bill is 231.00 untaxed."

    card = door.act(engine, "record_bill", {
        "supplier": supplier, "lines": [line], "date": "2026-10-21", "goods_received": "GR-2026-00003"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Goods"]["value"] == "12 x Wool Throw @ 21.00 = 252.00, from GR-2026-00003"
    assert rows["Goods"]["amounts"] == ["21.00", "252.00"]
    assert rows["Untaxed"]["amounts"] == ["252.00"]
    assert rows["Tax"]["value"] == "VAT 20% on 252.00 = 50.40"
    assert rows["Tax"]["amounts"] == ["252.00", "50.40"]
    assert rows["Total"]["amounts"] == ["302.40"]
    assert rows[f"Owed to {supplier} after this bill"]["amounts"] == ["1918.80"]
    assert card["warnings"] == [WARNING]
    posted = _yes(engine, card, owner)
    bill_number = posted["data"]["number"]
    assert posted["data"]["total"] == "302.40"
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in posted["ledger"][0]["lines"]] == [
        ("2211", "debit", "50.40"), ("2100", "credit", "50.40")]
    assert len(posted["ledger"]) == 1
    assert _bill_lines(engine, cid, bill_number) == [("1300", Decimal("252.00"), "12 x Wool Throw @ 21.00", None)]
    with engine.connect() as conn:
        taken = conn.execute(select(supplier_payable.c.source_number, supplier_payable.c.outstanding).where(
            supplier_payable.c.company_id == cid,
            supplier_payable.c.source_type == "stock_goods_received",
            supplier_payable.c.status == "open")).all()
    assert [(r.source_number, r.outstanding) for r in taken] == [(bill_number, Decimal("252.00"))]
    read = door.act(engine, "get_metric", {"metric": "payables"}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["value"] == "1918.80"


def test_two_lines_one_without_a_rate_and_one_without_an_account(engine):
    owner = door.person(engine)
    supplier = "Harrow Kiln Works"
    cid = _books(engine, supplier, ["Slate Coaster", "Ash Board"])
    _, number = _receive(engine, owner, supplier, [
        {"item": "Slate Coaster", "quantity": "10", "rate": "3.25"},
        {"item": "Ash Board", "quantity": "4", "rate": "18.10"}], "2026-10-20")
    card = door.act(engine, "record_bill", {
        "supplier": supplier, "date": "2026-10-21", "goods_received": number,
        "lines": [{"item": "slate coaster", "quantity": "10"}, {"amount": "72.40", "note": "boards"}]}, owner)
    assert card["kind"] == "card", card
    goods = [row for row in card["rows"] if row["label"] == "Goods"]
    assert [(row["value"], row["amounts"]) for row in goods] == [
        (f"10 x Slate Coaster @ 3.25 = 32.50, from {number}", ["3.25", "32.50"]),
        (f"72.40, from {number}, boards", ["72.40"])]
    assert _rows(card)["Total"]["amounts"] == ["104.90"]
    assert {"field": "lines.0.rate", "value": "3.25", "why": "receipt_rate",
            "text": f"3.25: you did not send rate, so the rate of Slate Coaster on {number} is used."
            } in card["filled_in"]
    assert card["warnings"] == [WARNING]
    posted = _yes(engine, card, owner)
    assert posted["ledger"] == []
    assert _bill_lines(engine, cid, posted["data"]["number"]) == [
        ("1300", Decimal("32.50"), "10 x Slate Coaster @ 3.25", None),
        ("1300", Decimal("72.40"), f"Goods of {number}, boards", None)]
    read = door.act(engine, "get_metric", {"metric": "payables"}, owner)
    assert read["data"]["value"] == "104.90"


def test_a_sum_that_is_not_what_the_delivery_owes_is_refused(engine):
    owner = door.person(engine)
    supplier = "Harrow Kiln Works"
    cid = _books(engine, supplier, ["Slate Coaster", "Ash Board"])
    _, number = _receive(engine, owner, supplier, [
        {"item": "Slate Coaster", "quantity": "10", "rate": "3.25"},
        {"item": "Ash Board", "quantity": "4", "rate": "18.10"}], "2026-10-20")
    refused = door.act(engine, "record_bill", {
        "supplier": supplier, "date": "2026-10-21", "goods_received": number,
        "lines": [{"item": "Slate Coaster", "quantity": "10", "rate": "3.30"},
                  {"item": "Ash Board", "quantity": "4"}]}, owner)
    assert refused["code"] == "bill_differs_from_receipt", refused
    assert refused["text"] == f"{number} is owed at 104.90; this bill is 105.40."
    refused = door.act(engine, "record_bill", {
        "supplier": supplier, "date": "2026-10-21", "goods_received": number,
        "lines": [{"item": "Oak Bowl", "quantity": "1", "rate": "104.90"}]}, owner)
    assert refused["code"] in ("item_unknown", "item_ambiguous"), refused
    with engine.connect() as conn:
        assert conn.execute(select(bill_tables.purchase_bill.c.id).where(
            bill_tables.purchase_bill.c.company_id == cid)).first() is None


def test_a_normal_bill_still_refuses_the_stock_account(engine):
    owner = door.person(engine)
    _books(engine, "Harrow Kiln Works", ["Slate Coaster"])
    refused = door.act(engine, "record_bill", {
        "supplier": "Harrow Kiln Works", "date": "2026-10-21",
        "lines": [{"account": "1300", "amount": "32.50"}]}, owner)
    assert refused["code"] == "account_not_expense", refused


def test_a_landed_cost_is_not_offered_a_line_of_a_bill_that_took_over_a_delivery(engine):
    owner = door.person(engine)
    supplier = "Harrow Kiln Works"
    _books(engine, supplier, ["Slate Coaster"])
    _, first = _receive(engine, owner, supplier,
                        [{"item": "Slate Coaster", "quantity": "10", "rate": "3.25"}], "2026-10-20")
    bill = _yes(engine, door.act(engine, "record_bill", {
        "supplier": supplier, "date": "2026-10-21", "goods_received": first,
        "lines": [{"item": "Slate Coaster", "quantity": "10"}]}, owner), owner)["data"]["number"]
    _, second = _receive(engine, owner, supplier,
                         [{"item": "Slate Coaster", "quantity": "20", "rate": "3.25"}], "2026-10-22")
    refused = door.act(engine, "add_landed_cost", {
        "receipts": [second], "charge": "32.50", "bill": bill, "date": "2026-10-22"}, owner)
    assert refused["code"] == "charge_not_on_bill", refused
    assert refused["text"].startswith(f"{bill} holds no expense line")
    # The delivery the bill took over is no longer an open delivery: the one left is named.
    refused = door.act(engine, "record_bill", {
        "supplier": supplier, "date": "2026-10-22", "lines": [{"item": "Slate Coaster", "quantity": "20"}]}, owner)
    assert refused["code"] == "goods_line_no_order", refused
    assert f"{second} brought goods, and 65.00 is still owed on it." in refused["text"]


def test_freight_on_a_bill_line_is_looked_for_among_the_cost_accounts_first(engine):
    owner = door.person(engine)
    supplier = "Harrow Kiln Works"
    cid = _books(engine, supplier, [])
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=cid)
        accounts.create_account(ctx, number="4170", name="Carriage and Freight Income", root="income",
                                parent="4000", account_type=None)
        accounts.create_account(ctx, number="5150", name="Freightage", root="expense",
                                parent="5000", account_type=None)
    asked = door.act(engine, "record_bill", {
        "supplier": supplier, "date": "2026-10-21", "lines": [{"account": "freight", "amount": "40.00"}]}, owner)
    assert asked["code"] == "account_ambiguous", asked
    assert [choice["label"] for choice in asked["choices"]] == ["5150 Freightage"]
    card = door.act(engine, "record_bill", {
        "supplier": supplier, "date": "2026-10-21",
        "lines": [{"account": asked["choices"][0]["label"], "amount": "40.00"}]}, owner)
    posted = _yes(engine, card, owner)
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in posted["ledger"][0]["lines"]] == [
        ("5150", "debit", "40.00"), ("2100", "credit", "40.00")]
    with engine.begin() as conn:
        accounts.create_account(company_ctx(conn, company_id=cid), number="5160", name="Inbound Freight",
                                root="expense", parent="5000", account_type=None)
    card = door.act(engine, "record_bill", {
        "supplier": supplier, "date": "2026-10-21", "lines": [{"account": "Freight", "amount": "40.00"}]}, owner)
    assert card["kind"] == "card", card
    assert "Inbound Freight" in [row["label"] for row in card["rows"]]


def test_a_bill_that_took_over_a_delivery_cannot_be_covered_or_credited(engine):
    owner = door.person(engine)
    supplier = "Harrow Kiln Works"
    cid = _books(engine, supplier, ["Slate Coaster"])
    _yes(engine, door.act(engine, "add_item", {"name": "Haulage", "price": "32.50", "unit": "each",
                                               "kind": "service"}, owner), owner)
    _yes(engine, door.act(engine, "create_purchase_order", {
        "supplier": supplier, "delivery_date": "2026-10-30",
        "lines": [{"item": "Haulage", "quantity": "1", "rate": "32.50", "account": "Electricity"}]}, owner), owner)
    taken = []
    for line in ({"item": "Slate Coaster", "quantity": "10"}, {"account": "Electricity", "amount": "32.50"}):
        _, number = _receive(engine, owner, supplier,
                             [{"item": "Slate Coaster", "quantity": "10", "rate": "3.25"}], "2026-10-20")
        bill = _yes(engine, door.act(engine, "record_bill", {
            "supplier": supplier, "date": "2026-10-21", "goods_received": number, "lines": [line]}, owner),
            owner)["data"]["number"]
        taken.append((bill, number))
    before = snapshot(engine)
    for bill, number in taken:
        refused = door.act(engine, "cover_bill_with_order", {
            "bill": bill, "order": "PO-2026-00001",
            "lines": [{"bill_line": 1, "item": "Haulage", "quantity": "1", "rate": "32.50"}]}, owner)
        assert refused["kind"] == "refusal", refused
        assert refused["code"] == "took_over_receipt", refused
        assert refused["text"] == (f"{bill} took over goods receipt {number}, so its lines hold the goods of that "
                                   "delivery and cannot be covered with an order.")
        for credit in ({"bill_line": 1, "quantity": "1"}, {"item": "Slate Coaster", "quantity": "1"}):
            refused = door.act(engine, "record_supplier_credit", {"bill": bill, "lines": [credit]}, owner)
            assert refused["code"] == "credit_line_no_item", refused
            assert refused["text"] == (f"{bill} took over goods receipt {number}; its lines hold the goods of that "
                                       "delivery, so they cannot be credited in ERPClaw yet.")
    assert changes(before, snapshot(engine)) == {}
    with engine.connect() as conn:
        assert stock.verify_stock(company_ctx(conn, company_id=cid)) == []


def test_lines_a_bill_that_takes_over_a_delivery_refuses(engine):
    owner = door.person(engine)
    supplier = "Harrow Kiln Works"
    cid = _books(engine, supplier, ["Slate Coaster"])
    _yes(engine, door.act(engine, "add_account", {"name": "Yard Stock", "parent": "1000", "number": "1301"},
                          owner), owner)
    _yes(engine, door.act(engine, "change_account", {"account": "1301", "role": "stock"}, owner), owner)
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=cid)
        yard = stock.create_warehouse(ctx, "Yard", ledger.account_by_number(ctx, "1301")["id"])
        iid = new_id()
        conn.execute(m.item.insert().values(id=iid, company_id=cid, name="Ash Board", unit="unit",
                                            standard_rate="1.00"))
        stock.make_stock_item(ctx, iid, "moving_average", yard)
    _, one = _receive(engine, owner, supplier, [{"item": "Slate Coaster", "quantity": "10", "rate": "3.25"}],
                      "2026-10-20")
    _, two = _receive(engine, owner, supplier, [
        {"item": "Slate Coaster", "quantity": "10", "rate": "3.25"},
        {"item": "Ash Board", "quantity": "4", "rate": "18.10"}], "2026-10-20")

    def refused(receipt, line, code, field):
        out = door.act(engine, "record_bill", {
            "supplier": supplier, "date": "2026-10-21", "goods_received": receipt, "lines": [line]}, owner)
        assert out["kind"] == "refusal", out
        assert (out["code"], out.get("field")) == (code, field), out
        return out["text"]

    goods = {"item": "Slate Coaster", "quantity": "10"}
    assert refused(one, {**goods, "order": "PO-2026-00001"}, "bill_line_mixed", "lines.0.order") == (
        f"{one} came without an order, so a line of this bill names no order and no receipt.")
    assert refused(one, {**goods, "receipt": one}, "bill_line_mixed", "lines.0.receipt") == (
        f"{one} came without an order, so a line of this bill names no order and no receipt.")
    assert refused(one, {"item": "Ash Board", "quantity": "4", "rate": "8.125"}, "goods_not_on_receipt",
                   "lines.0.item") == f"Ash Board is not on {one}."
    assert refused(two, {"amount": "104.90"}, "bill_line_mixed", "lines.0.item") == (
        f"{two} brought goods into more than one stock account. Give each line of the bill with its item and "
        "quantity.")
    _yes(engine, door.act(engine, "set_match_tolerances", {"bill_needs_order": True}, owner), owner)
    for line in (goods, {"amount": "32.50"}):
        assert refused(one, line, "order_required", "goods_received") == (
            f"These books bill only from purchase orders, and {one} came without one.")
    with engine.connect() as conn:
        assert conn.execute(select(bill_tables.purchase_bill.c.id).where(
            bill_tables.purchase_bill.c.company_id == cid)).first() is None
