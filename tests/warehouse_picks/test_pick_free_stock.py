"""A pick takes free stock only: on hand less reserved, less what the warehouse's other open pick lists hold of the
item. An order already on an open list has nothing left to pick.
"""
from __future__ import annotations

from pick_books import approved, figures, fresh, order, pick, refused


def test_reserved_stock_is_not_picked(engine):
    b = fresh(engine)
    approved(b, "reserve_stock", item="Widget", quantity="40", purpose="Job 12")
    number = order(b, "Acme Corporation", ("Widget", "70"))
    short = refused(b, "make_pick_list", {"order": number})
    assert short.code == "pick_short"
    assert "Only 60 unit of Widget are free" in short.args[0] and "40 reserved" in short.args[0]
    shown, _ = pick(b, order(b, "Hooli", ("Widget", "60")))
    assert figures(shown) == {"60 x Widget": ["60"], "Free after Widget": ["0"]}


def test_two_open_picks_of_one_item_both_hold_their_stock(engine):
    b = fresh(engine)
    first, second, third = (order(b, c, ("Widget", q)) for c, q in (
        ("Acme Corporation", "30"), ("Hooli", "50"), ("Initech", "30")))
    shown, _ = pick(b, first)
    assert figures(shown) == {"30 x Widget": ["30"], "Free after Widget": ["70"]}
    shown, _ = pick(b, second)
    assert figures(shown) == {"50 x Widget": ["50"], "Free after Widget": ["20"]}
    short = refused(b, "make_pick_list", {"order": third})
    assert short.code == "pick_short"
    assert "Only 20 unit of Widget are free" in short.args[0] and "80 on other open pick lists" in short.args[0]


def test_an_order_on_an_open_list_has_nothing_left_to_pick(engine):
    b = fresh(engine)
    number = order(b, "Acme Corporation", ("Widget", "30"))
    pick(b, number)
    got = refused(b, "make_pick_list", {"order": number})
    assert got.code == "nothing_to_pick" and number in got.args[0]


def test_an_unknown_or_cancelled_order_is_refused(engine):
    b = fresh(engine)
    assert refused(b, "make_pick_list", {"order": "SO-2026-00099"}).code == "order_unknown"
    number = order(b, "Acme Corporation", ("Widget", "30"))
    approved(b, "cancel_sales_order", order=number)
    assert refused(b, "make_pick_list", {"order": number}).code == "order_closed"
