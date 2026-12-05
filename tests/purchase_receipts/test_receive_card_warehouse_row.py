"""The receive card always names its warehouse, also when every unit is rejected: the one named,
else the order's, the only warehouse or the company's default one, listed under filled_in."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from buying import BOARD, TODAY, WAREHOUSE, WIRE, create_order, on_hand, receive_card, rows, setup_books
from erpclaw_core import door
from erpclaw_core.common import company_ctx

pytestmark = pytest.mark.usefixtures("every_feature")

BACK = "Back Store"


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def _add_warehouse(eng, name):
    from erpclaw_stock import service as stock

    with eng.begin() as conn:
        return stock.create_warehouse(company_ctx(conn), name)


def _warehouse_id(eng, name):
    from erpclaw_stock import tables as t

    with eng.connect() as conn:
        return conn.execute(select(t.warehouse.c.id).where(t.warehouse.c.name == name)).scalar_one()


def _receipt_warehouse(eng, number):
    from erpclaw_purchases.order_tables import purchase_receipt

    with eng.connect() as conn:
        return conn.execute(select(purchase_receipt.c.warehouse_id).where(
            purchase_receipt.c.number == number)).scalar_one()


def _filled_warehouse(card):
    return [p for p in card["filled_in"] if p["field"] == "warehouse"]


def _all_rejected(eng, owner, number, warehouse=None):
    return receive_card(eng, owner, number, [
        {"item": BOARD, "received": "3", "rejected": "3", "reason": "broken"}], warehouse=warehouse)


def test_all_rejected_names_the_only_warehouse(books):
    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    card = _all_rejected(eng, owner, number)
    found = rows(card)
    assert found["Warehouse"]["value"] == WAREHOUSE
    assert all(row["value"] != "" for row in card["rows"] if row["label"] == "Warehouse")
    assert {p["field"]: p["value"] for p in card["filled_in"]} == {
        "date": TODAY, "warehouse": WAREHOUSE}
    assert _filled_warehouse(card)[0]["why"] == "only_one"
    assert found["Total"]["amounts"] == ["0.00"]
    assert found["Received"]["value"] == "0 of 10 received, 3 rejected, 7 still missing"
    assert [w for w in card["warnings"] if "still missing" in w] == [
        "7 of Circuit Board still missing"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _receipt_warehouse(eng, posted["data"]["number"]) == _warehouse_id(eng, WAREHOUSE)
    assert on_hand(eng, owner, BOARD) == "40"


def test_all_rejected_with_a_named_warehouse_fills_nothing(books):
    eng, owner = books
    _add_warehouse(eng, BACK)
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    card = _all_rejected(eng, owner, number, warehouse=BACK)
    assert rows(card)["Warehouse"]["value"] == BACK
    assert _filled_warehouse(card) == []
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _receipt_warehouse(eng, posted["data"]["number"]) == _warehouse_id(eng, BACK)


def test_all_rejected_among_several_takes_the_company_default(books):
    eng, owner = books
    _add_warehouse(eng, BACK)
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    card = _all_rejected(eng, owner, number)
    assert rows(card)["Warehouse"]["value"] == WAREHOUSE
    filled = _filled_warehouse(card)
    assert [(p["value"], p["why"]) for p in filled] == [(WAREHOUSE, "stock_default")]


def test_all_rejected_takes_the_order_lines_warehouse(books):
    """An order line that names a warehouse wins over the company default. The order line's
    warehouse is set on the request in memory, since the order line's row keeps it as written."""
    import dataclasses

    from erpclaw_purchases import receipts

    eng, owner = books
    back = _add_warehouse(eng, BACK)
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    inp = receipts.ReceivePurchaseOrderInput(order=number, lines=[
        receipts.ReceiptLineInput(item=BOARD, received="3", rejected="3", reason="broken")])
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        request = receipts._request(ctx, inp)
        request = dataclasses.replace(request, lines=tuple(
            dataclasses.replace(line, order_line={**line.order_line, "warehouse_id": back})
            for line in request.lines))
        plan = receipts.plan_receipt(ctx, request)
        card = receipts.preview_receipt(ctx, request).card.as_dict()
    assert plan.header_warehouse == back
    assert plan.warehouse_filled == {
        "value": BACK, "why": "order",
        "text": "Back Store: you did not name a warehouse, so the order's is used."}
    assert dict(card["lines"])["Warehouse"] == BACK
    assert [(p["field"], p["value"]) for p in card["filled_in"]] == [
        ("date", TODAY), ("warehouse", BACK)]


def test_all_rejected_asks_when_no_warehouse_is_the_default(books):
    from erpclaw_stock import tables as t

    eng, owner = books
    _add_warehouse(eng, BACK)
    with eng.begin() as conn:
        conn.execute(t.warehouse.update().values(is_default=False))
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    asked = door.act(eng, "receive_purchase_order", {"order": number, "lines": [
        {"item": BOARD, "received": "3", "rejected": "3", "reason": "broken"}]}, owner)
    assert asked["kind"] == "refusal", asked
    assert asked["code"] == "warehouse_ambiguous"
    assert WAREHOUSE in asked["text"] and BACK in asked["text"]


def test_part_rejected_lines_keep_the_stock_choice(books):
    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "6", "rate": "30.00"},
        {"item": WIRE, "quantity": "4", "rate": "28.00"}])
    card = receive_card(eng, owner, number, [
        {"item": BOARD, "received": "2"},
        {"item": WIRE, "received": "1", "rejected": "1", "reason": "cut short"}])
    assert rows(card)["Warehouse"]["value"] == WAREHOUSE
    filled = _filled_warehouse(card)
    assert [(p["value"], p["why"]) for p in filled] == [(WAREHOUSE, "stock_default")]
    assert [w for w in card["warnings"] if "still missing" in w] == [
        "4 of Circuit Board still missing", "3 of Copper Wire still missing"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _receipt_warehouse(eng, posted["data"]["number"]) == _warehouse_id(eng, WAREHOUSE)
