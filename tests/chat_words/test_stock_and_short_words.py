"""The words that the model hears about what is short and what is free to promise."""
from __future__ import annotations

import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "stock_reservations"))

from reservation_books import fresh, reserve  # noqa: E402

from erpclaw_core.common import company_ctx  # noqa: E402
from erpclaw_core.contracts import check_answer  # noqa: E402
from erpclaw_core.plugins import REGISTRY  # noqa: E402
from erpclaw_stock import stock_views as views  # noqa: E402

SHORT = ("What is short, and what to buy: for the open customer orders, for the parts of products to make, "
         "and for the reorder levels. Use this for any question about what is short.")


def _read(b):
    with b.engine.connect() as conn:
        out = views.list_stock(company_ctx(conn, company_id=b.company), views.ListStock())
    check_answer(views.LIST_STOCK, out)  # the amounts stand in the order of the text, as the door asks
    return out


def _order(b, quantity):
    _, out = b.run("create_sales_order", customer="Acme Corporation",
                   items=[{"item": "Widget", "quantity": quantity}], delivery_date="2026-11-30")
    assert out.status == "committed", out.text
    return out.data["number"]


def test_the_reorder_read_says_it_answers_what_is_short(engine):
    assert REGISTRY.contracts["list_reorder_proposals"].description == SHORT
    from erpclaw_books_server import areas

    assert dict((key, words) for key, words, _tools in areas.AREAS)["reorder"] == SHORT


def test_the_stock_read_names_what_open_orders_hold(engine):
    b = fresh(engine)
    assert "due on open orders" not in _read(b).text
    _order(b, 10)
    found = _read(b)
    assert ("Widget @ Main Warehouse: 100 unit on hand, 0 reserved, 100 available, "
            "10 due on open orders, 90 free after them") in found.text
    assert [(a.what, a.value) for a in found.amounts if a.what in ("on_orders", "free_after_orders")] == [
        ("on_orders", "10"), ("free_after_orders", "90")]


def test_a_reservation_for_the_order_is_not_counted_twice(engine):
    b = fresh(engine)
    number = _order(b, 10)
    _, out = reserve(b, item="Widget", quantity="6", purpose="Order", order=number)
    assert out.status == "committed", out.text
    text = _read(b).text
    assert "100 unit on hand, 6 reserved, 94 available, 4 due on open orders, 90 free after them" in text


def _holds(b, monkeypatch, answer):
    from erpclaw_stock import reservations as rsv

    def fake(ctx, caller, name, args):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(rsv, "call_service", fake)
    with b.engine.connect() as conn:
        return rsv.order_holds(company_ctx(conn, company_id=b.company))


def test_no_order_holds_with_the_sales_plugin_off(engine, monkeypatch):
    from erpclaw_core.common import Refusal

    b = fresh(engine)
    assert _holds(b, monkeypatch, Refusal("off", "plugin_not_enabled")) == {}


def test_an_order_line_with_no_warehouse_holds_nothing(engine, monkeypatch):
    b = fresh(engine)
    line = {"item_id": "i-1", "warehouse_id": None, "due": "5", "number": "SO-1"}
    assert _holds(b, monkeypatch, {"lines": [line]}) == {}
