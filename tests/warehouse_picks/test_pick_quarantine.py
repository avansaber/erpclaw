"""A pick list never takes from a quarantine bin: the proposal leaves those bins out and names what it left, a
named quarantine bin is refused, a shortage the quarantine goods alone could fill says so, and confirming a list
whose bin has become a quarantine bin is refused. The free figure still counts the quarantined goods as free.
"""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

import erpclaw_warehouse.picks as picks
from erpclaw_core.common import company_ctx
from erpclaw_stock import reservations as rsv
from erpclaw_warehouse import tables as t

from pick_books import DAY, amounts, approved, figures, fresh, order, pick, read, refused

LEFT_OUT = ("Left out: bin Q-01 holds 4 unit of Gizmo in quarantine; a pick list never takes from a "
            "quarantine bin.")
QUARANTINE_WORDS = ("Bin Q-01 is a quarantine bin; a pick list never takes from it. Move the goods out with "
                   "move_between_bins first, or name another bin.")


@pytest.fixture
def split_stock(engine):
    """One item with exactly 10 units in Main Warehouse: 6 in the plain bin A-01 and 4 in the quarantine bin
    Q-01, and an order for 5 of it with Acme Corporation."""
    b = fresh(engine)
    b.item("Gizmo", "60.00")
    b.receive("Gizmo", "Main Warehouse", "10", "40.00", DAY)
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    approved(b, "add_bin", warehouse="Main Warehouse", code="Q-01", kind="quarantine")
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Gizmo", quantity="6", to_bin="A-01")
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Gizmo", quantity="4", to_bin="Q-01")
    return b, order(b, "Acme Corporation", ("Gizmo", "5"))


def test_the_pick_proposes_only_the_free_bin(split_stock):
    b, number = split_stock
    shown, out = pick(b, number)
    assert figures(shown) == {"5 x Gizmo from A-01": ["5"], "Free after Gizmo": ["5"], "Left out": ["4"]}
    assert ["Left out", LEFT_OUT] in shown.card["lines"]
    assert LEFT_OUT in out.text
    assert amounts(read(b, "get_pick_list", pick=out.data["number"])) == [
        ("to_pick", "Gizmo | A-01", "5"), ("picked", "Gizmo | A-01", "0")]


def test_a_named_quarantine_bin_is_refused(split_stock):
    b, number = split_stock
    got = refused(b, "make_pick_list", {"order": number, "lines": [
        {"item": "Gizmo", "quantity": "4", "bin": "Q-01"}]})
    assert got.code == "pick_quarantine_bin"
    assert got.args[0] == QUARANTINE_WORDS
    with b.engine.connect() as conn:
        held = conn.execute(select(func.count()).select_from(t.pick).where(
            t.pick.c.company_id == b.company)).scalar_one()
    assert held == 0


def test_only_quarantine_could_fill_it(engine):
    b = fresh(engine)
    b.item("Gizmo", "60.00")
    b.receive("Gizmo", "Main Warehouse", "10", "40.00", DAY)
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    approved(b, "add_bin", warehouse="Main Warehouse", code="Q-01", kind="quarantine")
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Gizmo", quantity="6", to_bin="A-01")
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Gizmo", quantity="4", to_bin="Q-01")
    number = order(b, "Acme Corporation", ("Gizmo", "8"))
    got = refused(b, "make_pick_list", {"order": number})
    assert got.code == "pick_short"
    assert got.args[0] == ("Only 6 unit of Gizmo are free in Main Warehouse (10 on hand); the pick needs 8. "
                            "4 more sit in quarantine bins (Q-01).")


def test_a_short_pick_with_reserved_stock_reports_only_the_eligible_bin(split_stock):
    """Reserved stock is promised at warehouse level: a short pick still reports the 6 units in the plain
    bin, the full free figure being 6 once the 4 reserved units come off the 10 on hand."""
    b, _number = split_stock
    approved(b, "reserve_stock", item="Gizmo", quantity="4", purpose="Job 12")
    number = order(b, "Acme Corporation", ("Gizmo", "8"))
    got = refused(b, "make_pick_list", {"order": number})
    assert got.code == "pick_short"
    assert got.args[0] == ("Only 6 unit of Gizmo are free in Main Warehouse (10 on hand, 4 reserved); "
                            "the pick needs 8.")


def test_the_confirm_check(split_stock, monkeypatch):
    b, number = split_stock
    _, out = pick(b, number)
    real = picks._stock

    def doubled(ctx, service, **inp):
        found = real(ctx, service, **inp)
        if service != "warehouse_bins":
            return found
        return {**found, "bins": [
            {**one, "kind": "quarantine" if one["code"] == "A-01" else one["kind"]}
            for one in found["bins"]]}

    monkeypatch.setattr(picks, "_stock", doubled)
    got = refused(b, "confirm_pick", {"pick": out.data["number"]})
    assert got.code == "pick_quarantine_bin"
    assert got.args[0] == ("Bin A-01 is a quarantine bin; a pick list never takes from it. Move the goods out "
                            "with move_between_bins first, or name another bin.")
    assert read(b, "get_pick_list", pick=out.data["number"]).data["status"] == "open"


def test_the_free_figure_is_unchanged(split_stock):
    b, _number = split_stock
    with b.engine.connect() as conn:
        found = rsv.free_quantity(company_ctx(conn, company_id=b.company), b.ids["Gizmo"],
                                  b.ids["Main Warehouse"])
    assert [(str(row["on_hand"]), str(row["free"])) for row in found["warehouses"]] == [("10", "10")]
