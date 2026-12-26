"""The stock list names the lots an item holds, and the cost of one unit on average, in the order of its text."""
from __future__ import annotations

from decimal import Decimal

from erpclaw_core import approvals
from erpclaw_core.plugins import REGISTRY
from stock_view_helpers import (amount_rows, company, make_item, make_supplier, make_warehouse, read_list_stock,
                                receive)

DAY = "2026-10-20"
WHERE = "Glass Jar @ Main Warehouse"


def _books(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Glass Jar", rate="5.00", method="fifo", lot_tracked=True)
    make_supplier(engine, cid, "Elm Bearing Foundry")
    return cid


def test_two_lots_and_a_rest_with_no_lot(engine):
    cid = _books(engine)
    # 25 jars come in by a count with no lot, so no lot holds them; then two lots are received
    card = approvals.propose(engine, REGISTRY.contracts["record_stock_count"],
                             {"date": DAY, "lines": [{"item": "Glass Jar", "warehouse": "Main Warehouse",
                                                       "counted": "25", "rate": "5.00"}]}, company_id=cid)
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    receive(engine, cid, "Elm Bearing Foundry",
            [{"item": "Glass Jar", "quantity": "40", "rate": "5.00", "lot": "A-1", "expiry": "2031-07-09"},
             {"item": "Glass Jar", "quantity": "60", "rate": "5.00", "lot": "B-2"}],
            DAY, warehouse="Main Warehouse")
    out = read_list_stock(engine, cid, item="Glass Jar")
    assert out.text.splitlines()[0].endswith("; lots A-1 40 (expires 9 Jul 2031), B-2 60, and 25 with no lot")
    assert out.text.splitlines()[0].startswith(f"{WHERE}: 125 each on hand, 0 reserved, 125 available, ")
    rows = amount_rows(out.amounts)
    assert [r for r in rows if r[0] in ("lot_on_hand", "no_lot_on_hand")] == [
        ("lot_on_hand", WHERE, "40"), ("lot_on_hand", WHERE, "60"), ("no_lot_on_hand", WHERE, "25")]


def test_more_than_twenty_lots_say_how_many_more(engine):
    cid = _books(engine)
    for first in (1, 21):  # a receipt takes twenty lines
        receive(engine, cid, "Elm Bearing Foundry",
                [{"item": "Glass Jar", "quantity": "2", "rate": "5.00", "lot": f"L-{n:02d}"}
                 for n in range(first, min(first + 20, 22))],
                DAY, warehouse="Main Warehouse")
    out = read_list_stock(engine, cid, item="Glass Jar")
    row = out.text.splitlines()[0]
    assert "; lots L-01 2, L-02 2," in row
    assert row.endswith("L-20 2, and 1 more")
    assert "L-21" not in row
    assert [a.what for a in out.amounts].count("lot_on_hand") == 20


def test_more_than_one_item_gives_the_count_of_lots_only(engine):
    cid = _books(engine)
    make_item(engine, cid, "Cork", rate="1.00", method="fifo", lot_tracked=True)
    make_item(engine, cid, "Widget", rate="12.00", method="fifo")
    receive(engine, cid, "Elm Bearing Foundry",
            [{"item": "Glass Jar", "quantity": "10", "rate": "5.00", "lot": "A-1"},
             {"item": "Glass Jar", "quantity": "10", "rate": "5.00", "lot": "A-2"},
             {"item": "Glass Jar", "quantity": "10", "rate": "5.00", "lot": "A-3"},
             {"item": "Cork", "quantity": "5", "rate": "1.00", "lot": "C-1"},
             {"item": "Widget", "quantity": "5", "rate": "12.00"}],
            DAY, warehouse="Main Warehouse")
    out = read_list_stock(engine, cid)
    rows = out.text.splitlines()
    assert rows[0].startswith("Cork @ Main Warehouse: 5 each on hand") and rows[0].endswith("; 1 lot")
    assert rows[1].startswith(WHERE) and rows[1].endswith("; 3 lots")
    assert rows[2].endswith("USD")  # an item without lots says nothing of them
    assert not [a for a in out.amounts if a.what == "lot_on_hand"]


def test_the_total_line_gives_the_cost_of_one_on_average(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_item(engine, cid, "Widget", rate="12.00", method="moving_average")
    make_supplier(engine, cid, "Elm Bearing Foundry")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "100", "rate": "2.00"}],
            DAY, warehouse="Main Warehouse")
    receive(engine, cid, "Elm Bearing Foundry", [{"item": "Widget", "quantity": "200", "rate": "2.50"}],
            DAY, warehouse="Main Warehouse")
    out = read_list_stock(engine, cid, item="Widget")
    assert out.text.splitlines()[-1] == "TOTAL: 300 each on hand, 700.00 USD. Cost of one on average: 2.3333"
    assert amount_rows(out.amounts)[-1] == ("average_cost", "TOTAL", "2.3333")


def _card(engine, cid, action, fields):
    card = approvals.propose(engine, REGISTRY.contracts[action], fields, company_id=cid)
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text


def test_lots_other_units_an_open_order_and_the_total_line_together(engine):
    cid = _books(engine)
    _card(engine, cid, "add_unit", {"name": "crate", "category": "each", "factor": "12"})
    _card(engine, cid, "set_item_units", {"item": "Glass Jar", "purchase_unit": "crate"})
    _card(engine, cid, "record_stock_count", {"date": DAY, "lines": [
        {"item": "Glass Jar", "warehouse": "Main Warehouse", "counted": "25", "rate": "5.00"}]})
    receive(engine, cid, "Elm Bearing Foundry",
            [{"item": "Glass Jar", "quantity": "40", "rate": "5.00", "lot": "A-1", "expiry": "2031-07-09"},
             {"item": "Glass Jar", "quantity": "60", "rate": "5.00", "lot": "B-2"}],
            DAY, warehouse="Main Warehouse")
    _card(engine, cid, "create_sales_order", {"customer": "Acme Corporation", "delivery_date": "2026-11-30",
                                              "items": [{"item": "Glass Jar", "quantity": "10"}]})
    out = read_list_stock(engine, cid, item="Glass Jar")  # check_answer runs inside
    rows = out.text.splitlines()
    assert rows[0] == (
        "Glass Jar (crate = 12 each) @ Main Warehouse: 125 each on hand, 0 reserved, 125 available, "
        "10 due on open orders, 115 free after them, 625.00 USD; "
        "lots A-1 40 (expires 9 Jul 2031), B-2 60, and 25 with no lot")
    assert rows[-1] == "TOTAL: 125 each on hand, 625.00 USD. Cost of one on average: 5.00"


def test_the_cost_of_one_on_average_rounds_half_up_at_four_places():
    from types import SimpleNamespace

    from erpclaw_stock.stock_views import _average_cost

    ctx = SimpleNamespace(currency="USD")
    assert _average_cost(ctx, Decimal("1"), Decimal("32"))[0] == "0.0313"  # 0.03125 exactly
    assert _average_cost(ctx, Decimal("-1"), Decimal("32"))[0] == "-0.0313"
    assert _average_cost(ctx, Decimal("1"), Decimal("0")) is None
