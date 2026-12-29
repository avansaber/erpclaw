"""The reason stock gives for the warehouse it chose when none was named."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import update

from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.setup import create_company
from erpclaw_stock import service as stock
from conftest import file_books
from test_stock_rules import TRUSTED, ctx_of, item, receive


@pytest.fixture
def co(engine):
    engine = file_books(engine)
    return {"engine": engine, "company": create_company(engine, f"Why Co {new_id()[:8]}")}


def _chosen(co, item_id, qty, **kw):
    with co["engine"].connect() as conn:
        return stock.choose_warehouse(company_ctx(conn, company_id=co["company"]), item_id, qty, **kw)["chosen"]


def _books(co, names, *, item_default=None):
    """The warehouses (the first is the default of the books) and one stock item."""
    with co["engine"].begin() as conn:
        ctx = ctx_of(conn, co)
        whs = [stock.create_warehouse(ctx, n, default=i == 0) for i, n in enumerate(names)]
        iid = item(conn, co)
        stock.make_stock_item(ctx, iid, "moving_average",
                              default_warehouse=None if item_default is None else whs[item_default])
    return {"item": iid, "warehouses": whs}


def test_choose_warehouse_gives_the_reason_for_each_choice(co):
    """All five reasons in one books: first with one warehouse, then with a second one added."""
    with co["engine"].begin() as conn:
        ctx = ctx_of(conn, co)
        first = stock.create_warehouse(ctx, "Only", default=True)
        plain, own, tight, tracked = (item(conn, co, n) for n in ("Plain", "Own", "Tight", "Tracked"))
        stock.make_stock_item(ctx, plain, "moving_average")
        conn.execute(update(m.item).where(m.item.c.id == tracked).values(serial_tracked=True))
        stock.make_stock_item(ctx, tracked, "moving_average")
    one = {"item": plain, "warehouses": [first]}
    receive(co, one, "10", "1.00")
    assert _chosen(co, plain, "5") == {"warehouse": first, "qty": "10", "why": "only_one"}
    with co["engine"].begin() as conn:
        ctx = ctx_of(conn, co)
        second = stock.create_warehouse(ctx, "Second")
        stock.make_stock_item(ctx, own, "moving_average", default_warehouse=second)
        stock.make_stock_item(ctx, tight, "moving_average")
    both = [first, second]
    receive(co, {"item": plain, "warehouses": both}, "10", "1.00", wh=1)
    assert _chosen(co, plain, "5") == {"warehouse": first, "qty": "10", "why": "company_default"}
    receive(co, {"item": own, "warehouses": both}, "10", "1.00", wh=1)
    assert _chosen(co, own, "5") == {"warehouse": second, "qty": "10", "why": "item_default"}
    receive(co, {"item": tight, "warehouses": both}, "3", "1.00", wh=0)
    receive(co, {"item": tight, "warehouses": both}, "20", "1.00", wh=1)
    assert _chosen(co, tight, "5") == {"warehouse": second, "qty": "20", "why": "enough"}
    with co["engine"].begin() as conn:
        stock.receive_in(ctx_of(conn, co), "stock_receipt", "pr-walk", date(2026, 3, 2), [
            {"item": tracked, "warehouse": second, "qty": "1", "rate": "5.00", "serial": "SN-732"}],
            trusted=TRUSTED)
    assert _chosen(co, tracked, "1", serial="SN-732") == {"warehouse": second, "qty": "1", "why": "serial"}


def test_one_warehouse_wins_over_the_items_own_default(co):
    s = _books(co, ["Alone"], item_default=0)
    receive(co, s, "10", "1.00")
    assert _chosen(co, s["item"], "5")["why"] == "only_one"


def test_the_items_own_warehouse_then_the_default_of_the_books(co):
    s = _books(co, ["North", "South"], item_default=1)
    receive(co, s, "10", "1.00", wh=0)
    receive(co, s, "10", "1.00", wh=1)
    assert _chosen(co, s["item"], "5") == {"warehouse": s["warehouses"][1], "qty": "10", "why": "item_default"}
    # The item's own holds too little: the default of the books comes next.
    receive(co, s, "5", "1.00", wh=0)
    assert _chosen(co, s["item"], "12") == {"warehouse": s["warehouses"][0], "qty": "15",
                                            "why": "company_default"}


def test_the_default_of_the_books_when_the_item_has_none(co):
    s = _books(co, ["East", "West"])
    receive(co, s, "10", "1.00", wh=0)
    receive(co, s, "10", "1.00", wh=1)
    assert _chosen(co, s["item"], "5") == {"warehouse": s["warehouses"][0], "qty": "10",
                                           "why": "company_default"}


def test_the_only_one_that_holds_enough_is_enough(co):
    s = _books(co, ["Front", "Back"])
    receive(co, s, "3", "1.00", wh=0)
    receive(co, s, "20", "1.00", wh=1)
    assert _chosen(co, s["item"], "5") == {"warehouse": s["warehouses"][1], "qty": "20", "why": "enough"}


def test_a_named_warehouse_gives_no_reason(co):
    s = _books(co, ["Front", "Back"])
    receive(co, s, "20", "1.00", wh=1)
    chosen = _chosen(co, s["item"], "5", warehouse_id=s["warehouses"][1])
    assert chosen == {"warehouse": s["warehouses"][1], "qty": "20"}


def test_a_serial_number_gives_serial(co):
    s = _books(co, ["Front", "Back"])
    with co["engine"].begin() as conn:
        conn.execute(update(m.item).where(m.item.c.id == s["item"]).values(serial_tracked=True))
        stock.receive_in(ctx_of(conn, co), "stock_receipt", "pr-serial", date(2026, 3, 2), [
            {"item": s["item"], "warehouse": s["warehouses"][1], "qty": "1", "rate": "5.00", "serial": "SN-731"}],
            trusted=TRUSTED)
    assert _chosen(co, s["item"], "1", serial="SN-731") == {
        "warehouse": s["warehouses"][1], "qty": "1", "why": "serial"}
    # A serial with the warehouse named gives no reason.
    assert _chosen(co, s["item"], "1", warehouse_id=s["warehouses"][1], serial="SN-731") == {
        "warehouse": s["warehouses"][1], "qty": "1"}
