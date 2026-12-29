"""The card of a receipt against an order that names no warehouse says why the goods go to the one it shows: the
reason stock gives for each line, with the words of a receipt without an order."""
from __future__ import annotations

import pytest
from sqlalchemy import select, update

from buying import BOARD, WAREHOUSE, WIRE, create_order, receive_card, setup_books
from erpclaw_core import door, models as m
from erpclaw_core.common import company_ctx

pytestmark = pytest.mark.usefixtures("every_feature")

BACK = "Back Store"
UNNAMED = "you did not name a warehouse, "
ONLY_ONE = "and it is the only one."
ITEM_DEFAULT = "so the item's own warehouse is used."
COMPANY_DEFAULT = "so the default warehouse of the books is used."
ORDERS = "so the order's is used."
MIXED = "so the one of the order, of the item or of the books is used for each line."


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


HINGE = "Brass Hinge"
PUMP = "Water Pump"


def _add_hinge(eng, owner, warehouse, name=HINGE, serial_tracked=False):
    """An item that stock keeps, with its own warehouse (and its serial mark, when asked)."""
    from sqlalchemy import text

    from erpclaw_stock import service as stock

    card = door.act(eng, "add_item", {"name": name, "price": "5.00", "unit": "each"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        item_id = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == name)).scalar_one()
        stock.make_stock_item(ctx, item_id, "fifo", _warehouse_id(eng, warehouse))
        if serial_tracked:
            conn.execute(text("UPDATE item SET serial_tracked = :on WHERE id = :id"), {"on": True, "id": item_id})


def _order_line_names_none(eng, number, item):
    """The stored row of one order line names no warehouse, as in an order made before order lines named a
    warehouse. The row cannot be changed in the books, so its guard is off for this one write (the file books
    carry none)."""
    from sqlalchemy import text

    from erpclaw_purchases.order_tables import purchase_order, purchase_order_line

    with eng.begin() as conn:
        ctx = company_ctx(conn)
        item_id = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == item)).scalar_one()
        order_id = conn.execute(select(purchase_order.c.id).where(purchase_order.c.number == number)).scalar_one()
        guarded = conn.dialect.name == "postgresql"
        if guarded:
            conn.execute(text("ALTER TABLE purchase_order_line DISABLE TRIGGER USER"))
        conn.execute(update(purchase_order_line).where(
            purchase_order_line.c.order_id == order_id, purchase_order_line.c.item_id == item_id).values(
            warehouse_id=None))
        if guarded:
            conn.execute(text("ALTER TABLE purchase_order_line ENABLE TRIGGER USER"))


def _receipt_warehouse_name(eng, number):
    from erpclaw_purchases.order_tables import purchase_receipt
    from erpclaw_stock import tables as t

    with eng.connect() as conn:
        wid = conn.execute(select(purchase_receipt.c.warehouse_id).where(
            purchase_receipt.c.number == number)).scalar_one()
        return conn.execute(select(t.warehouse.c.name).where(t.warehouse.c.id == wid)).scalar_one()


def _default_warehouse(eng, name):
    """The company's default warehouse: the one named, or none."""
    from erpclaw_stock import tables as t

    with eng.begin() as conn:
        conn.execute(update(t.warehouse).values(is_default=False))
        if name is not None:
            conn.execute(update(t.warehouse).where(t.warehouse.c.name == name).values(is_default=True))


def _order(eng, owner, items):
    """An order made while the books have no default warehouse, so its lines name none."""
    _default_warehouse(eng, None)
    number, _, _ = create_order(eng, owner, [{"item": item, "quantity": "10", "rate": "30.00"} for item in items])
    return number


def _filled(card):
    return [(p["value"], p["why"], p["text"]) for p in card["filled_in"] if p["field"] == "warehouse"]


def _posted(eng, owner, card):
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted


def test_the_only_warehouse_is_the_reason_when_the_books_have_one(books):
    eng, owner = books
    number = _order(eng, owner, [BOARD])
    _default_warehouse(eng, WAREHOUSE)
    card = receive_card(eng, owner, number, [{"item": BOARD, "received": "4"}])
    assert _filled(card) == [(WAREHOUSE, "only_one", f"{WAREHOUSE}: {UNNAMED}{ONLY_ONE}")]
    _posted(eng, owner, card)


def test_the_item_own_warehouse_is_the_reason_when_the_item_has_one(books):
    eng, owner = books
    _add_warehouse(eng, BACK)
    _add_hinge(eng, owner, BACK)
    number, _, _ = create_order(eng, owner, [{"item": HINGE, "quantity": "10", "rate": "5.00"}])
    _order_line_names_none(eng, number, HINGE)
    card = receive_card(eng, owner, number, [{"item": HINGE, "received": "4"}])
    assert _filled(card) == [(BACK, "item_default", f"{BACK}: {UNNAMED}{ITEM_DEFAULT}")]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _receipt_warehouse_name(eng, posted["data"]["number"]) == BACK


def test_a_line_of_serial_numbers_gives_the_item_own_warehouse_as_its_reason(books):
    eng, owner = books
    _add_warehouse(eng, BACK)
    _add_hinge(eng, owner, BACK, name=PUMP, serial_tracked=True)
    number, _, _ = create_order(eng, owner, [{"item": PUMP, "quantity": "3", "rate": "180.00"}])
    _order_line_names_none(eng, number, PUMP)
    card = receive_card(eng, owner, number, [{"item": PUMP, "received": "3", "first_serial": "P-101",
                                              "serial_count": "3"}])
    assert _filled(card) == [(BACK, "item_default", f"{BACK}: {UNNAMED}{ITEM_DEFAULT}")]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _receipt_warehouse_name(eng, posted["data"]["number"]) == BACK


def test_the_default_warehouse_of_the_books_is_the_reason_when_nothing_else_names_one(books):
    eng, owner = books
    _add_warehouse(eng, BACK)
    number = _order(eng, owner, [BOARD])
    _default_warehouse(eng, WAREHOUSE)
    card = receive_card(eng, owner, number, [{"item": BOARD, "received": "4"}])
    assert _filled(card) == [(WAREHOUSE, "company_default", f"{WAREHOUSE}: {UNNAMED}{COMPANY_DEFAULT}")]
    assert "stock choice" not in str(card)
    _posted(eng, owner, card)


def test_the_order_line_is_the_reason_when_it_names_the_warehouse(books):
    eng, owner = books
    _add_warehouse(eng, BACK)
    number, _, _ = create_order(eng, owner, [{"item": BOARD, "quantity": "10", "rate": "30.00"}])
    card = receive_card(eng, owner, number, [{"item": BOARD, "received": "4"}])
    assert _filled(card) == [(WAREHOUSE, "order", f"{WAREHOUSE}: {UNNAMED}{ORDERS}")]
    _posted(eng, owner, card)


def test_lines_with_different_reasons_for_one_warehouse_say_so(books):
    eng, owner = books
    _add_warehouse(eng, BACK)
    _add_hinge(eng, owner, WAREHOUSE)
    number, _, _ = create_order(eng, owner, [{"item": BOARD, "quantity": "10", "rate": "30.00"},
                                             {"item": HINGE, "quantity": "10", "rate": "5.00"}])
    _order_line_names_none(eng, number, HINGE)  # the board line names the warehouse; the hinge line takes its item's
    card = receive_card(eng, owner, number, [{"item": BOARD, "received": "2"}, {"item": HINGE, "received": "3"}])
    assert _filled(card) == [(WAREHOUSE, "mixed", f"{WAREHOUSE}: {UNNAMED}{MIXED}")]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _receipt_warehouse_name(eng, posted["data"]["number"]) == WAREHOUSE


def test_all_goods_rejected_gives_the_default_of_the_books_as_the_reason(books):
    eng, owner = books
    _add_warehouse(eng, BACK)
    number = _order(eng, owner, [BOARD])
    _default_warehouse(eng, WAREHOUSE)
    card = receive_card(eng, owner, number, [{"item": BOARD, "received": "3", "rejected": "3", "reason": "broken"}])
    assert _filled(card) == [(WAREHOUSE, "company_default", f"{WAREHOUSE}: {UNNAMED}{COMPANY_DEFAULT}")]
    _posted(eng, owner, card)


def test_all_goods_rejected_in_books_with_one_warehouse_says_it_is_the_only_one(books):
    eng, owner = books
    number = _order(eng, owner, [BOARD])
    _default_warehouse(eng, WAREHOUSE)
    card = receive_card(eng, owner, number, [{"item": BOARD, "received": "3", "rejected": "3", "reason": "broken"}])
    assert _filled(card) == [(WAREHOUSE, "only_one", f"{WAREHOUSE}: {UNNAMED}{ONLY_ONE}")]
