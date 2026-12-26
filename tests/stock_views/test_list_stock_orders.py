"""The stock list with goods due on open customer orders: the answer passes the amount check of its contract, with
its amounts in the order of its text."""
from __future__ import annotations

import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "stock_reservations"))

from reservation_books import DAY, fresh  # noqa: E402

from erpclaw_core.common import company_ctx  # noqa: E402
from erpclaw_core.contracts import check_answer  # noqa: E402
from erpclaw_stock import stock_views as views  # noqa: E402

WHERE = "Widget @ Main Warehouse"


def _answer(b, **fields):
    """The read's answer as the door checks it: the amounts named by the contract and read in the order of the text."""
    with b.engine.connect() as conn:
        out = views.list_stock(company_ctx(conn, company_id=b.company), views.ListStock(**fields))
    return out, check_answer(views.LIST_STOCK, out)


def _order(b, item: str, quantity: int) -> None:
    _, out = b.run("create_sales_order", customer="Acme Corporation",
                   items=[{"item": item, "quantity": quantity}], delivery_date="2026-11-30")
    assert out.status == "committed", out.text


def _named(shown, of):
    return [(a["what"], a["value"]) for a in shown if a["of"] == of]


def test_an_order_of_ten_on_a_hundred_gives_an_answer_in_the_order_of_its_text(engine):
    b = fresh(engine)
    _order(b, "Widget", 10)
    out, shown = _answer(b)
    assert out.text.splitlines()[0] == (f"{WHERE}: 100 unit on hand, 0 reserved, 100 available, "
                                        "10 due on open orders, 90 free after them, 1,200.00 USD")
    assert _named(shown, WHERE) == [("on_hand", "100"), ("reserved", "0"), ("available", "100"),
                                    ("on_orders", "10"), ("free_after_orders", "90"), ("value", "1200.00")]
    assert _named(shown, "TOTAL") == [("on_hand", "100"), ("value", "1200.00"), ("average_cost", "12.00")]


def test_two_items_one_with_an_order_and_one_without(engine):
    b = fresh(engine)
    b.item("Gadget", "5.00")
    b.receive("Gadget", "Main Warehouse", "40", "3.00", DAY)
    _order(b, "Widget", 10)
    out, shown = _answer(b)
    assert out.data["count"] == 2
    assert _named(shown, "Gadget @ Main Warehouse") == [
        ("on_hand", "40"), ("reserved", "0"), ("available", "40"), ("value", "120.00")]
    assert _named(shown, WHERE) == [("on_hand", "100"), ("reserved", "0"), ("available", "100"),
                                    ("on_orders", "10"), ("free_after_orders", "90"), ("value", "1200.00")]
    assert "TOTAL" not in out.text  # two items: no total line


def test_an_item_filter_with_an_order(engine):
    b = fresh(engine)
    b.item("Gadget", "5.00")
    b.receive("Gadget", "Main Warehouse", "40", "3.00", DAY)
    _order(b, "Widget", 10)
    _order(b, "Gadget", 5)
    out, shown = _answer(b, item="Gadget")
    assert out.data["count"] == 1
    assert _named(shown, "Gadget @ Main Warehouse") == [
        ("on_hand", "40"), ("reserved", "0"), ("available", "40"),
        ("on_orders", "5"), ("free_after_orders", "35"), ("value", "120.00")]


def test_the_total_line_follows_a_row_with_an_order(engine):
    b = fresh(engine)
    _order(b, "Widget", 10)
    out, shown = _answer(b, item="Widget")
    assert out.text.splitlines()[-1] == "TOTAL: 100 unit on hand, 1,200.00 USD. Cost of one on average: 12.00"
    assert [a["what"] for a in shown] == ["on_hand", "reserved", "available", "on_orders", "free_after_orders",
                                          "value", "on_hand", "value", "average_cost"]
    assert _named(shown, "TOTAL") == [("on_hand", "100"), ("value", "1200.00"), ("average_cost", "12.00")]
