"""A count sheet line with no lot, for an item that holds lots, counts only the stock held outside any lot: its books
figure is the warehouse quantity less what the lots hold, and a loss leaves the stock outside the lots, never a lot.

The worked example: Glass Jar, kept by FIFO in Main Warehouse, holds 20 at 5.00 from before it was tracked by lot,
then lot A-77 100 and lot B-12 50, both at 5.00. Its count plan has three lines: B-12, A-77 and the rest.
"""
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import tables as t
from erpclaw_stock.lots import lots_on_hand

from count_plan_helpers import DAY, card_figures, opening, receive_lots, run, stocked

D = Decimal
JAR = "Glass Jar"


def _jar_with_lots_and_rest(engine) -> str:
    """Glass Jar with 20 outside lots, then lots A-77 100 and B-12 50, all at 5.00; a count of Main Warehouse
    planned by card; its number."""
    stocked(engine)
    run(engine, "add_item", {"name": JAR, "price": "8.00", "unit": "each", "kind": "stock",
                             "valuation_method": "fifo"})
    opening(engine, [{"item": JAR, "quantity": "20", "rate": "5.00"}])
    # the item card refuses a lot mark on goods already held; older books hold it, as the rest outside lots shows
    with engine.begin() as conn:
        conn.execute(m.item.update().where(m.item.c.name == JAR).values(lot_tracked=True,
                                                                        lot_required_on="receipt"))
    receive_lots(engine, JAR, [("A-77", "2027-06-30", "100", "5.00"), ("B-12", "2027-03-31", "50", "5.00")])
    return run(engine, "plan_stock_count", {"warehouse": "Main Warehouse"}).data["number"]


def _books(engine) -> tuple[dict[str, tuple[Decimal, Decimal]], tuple[Decimal, Decimal]]:
    """What each lot of Glass Jar holds in Main Warehouse, (quantity, value) by lot number, and the warehouse's
    whole (quantity, value)."""
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        item = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == JAR)).scalar_one()
        place = conn.execute(select(t.warehouse.c.id).where(
            t.warehouse.c.company_id == ctx.company_id, t.warehouse.c.name == "Main Warehouse")).scalar_one()
        hands = {h.number: (h.qty, h.value) for h in lots_on_hand(ctx, item, place) if h.qty > 0}
        head = conn.execute(select(t.head.c.qty, t.head.c.value).where(
            t.head.c.company_id == ctx.company_id, t.head.c.item_id == item,
            t.head.c.warehouse_id == place)).one()
    return hands, (D(head.qty), D(head.value))


def _posting(engine, voucher_id: str) -> list[tuple[str, Decimal, Decimal]]:
    """The count's ledger lines as (account number, debit, credit), or none when nothing posted."""
    with engine.connect() as conn:
        rows = conn.execute(select(m.account.c.number, m.ledger_entry.c.debit, m.ledger_entry.c.credit).join(
            m.posting, m.posting.c.id == m.ledger_entry.c.posting_id).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.posting.c.voucher_type == "stock_count", m.posting.c.voucher_id == voucher_id).order_by(
            m.ledger_entry.c.line_no)).all()
    return [(number, D(debit), D(credit)) for number, debit, credit in rows]


def _moves(engine, voucher_id: str) -> list[tuple[str, Decimal, Decimal, str | None]]:
    """The count's stock moves as (direction, quantity, value, lot id)."""
    e = t.entry
    with engine.connect() as conn:
        rows = conn.execute(select(e.c.direction, e.c.qty, e.c.value, e.c.lot_id).where(
            e.c.voucher_type == "stock_count", e.c.voucher_id == voucher_id).order_by(e.c.seq)).all()
    return [(direction, D(qty), D(value), lot) for direction, qty, value, lot in rows]


def _sheet(engine, plan: str, lines: list[dict]):
    card = approvals.propose(engine, REGISTRY.contracts["record_count_sheet"], {"plan": plan, "lines": lines})
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    return card, out


LOTS = {"B-12": (D("50"), D("250.00")), "A-77": (D("100"), D("500.00"))}


def test_the_three_plan_lines_counted_true_move_nothing(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    plan = _jar_with_lots_and_rest(engine)
    assert _books(engine) == (LOTS, (D("170"), D("850.00")))
    card, out = _sheet(engine, plan, [{"item": JAR, "lot": "B-12", "quantity": "50"},
                                      {"item": JAR, "lot": "A-77", "quantity": "100"},
                                      {"item": JAR, "quantity": "20"}])
    shown = card_figures(card.card)
    assert shown[f"{JAR} lot B-12"][:3] == ["50", "50", "0"]
    assert shown[f"{JAR} lot A-77"][:3] == ["100", "100", "0"]
    assert shown[JAR][:3] == ["20", "20", "0"]
    assert out.data["adjustments"] == 0
    assert _moves(engine, out.data["voucher_id"]) == []
    assert _posting(engine, out.data["voucher_id"]) == []
    assert _books(engine) == (LOTS, (D("170"), D("850.00")))


def test_the_line_with_no_lot_short_by_two_loses_two_from_outside_the_lots(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    plan = _jar_with_lots_and_rest(engine)
    card, out = _sheet(engine, plan, [{"item": JAR, "quantity": "18"}])
    assert card_figures(card.card)[JAR] == ["20", "18", "-2", "10.00"]
    assert out.data["adjustments"] == 1
    assert _moves(engine, out.data["voucher_id"]) == [("out", D("2"), D("10.00"), None)]
    # 1300 Inventory and 5200 Stock Adjustment, the accounts these books are set up with
    assert sorted(_posting(engine, out.data["voucher_id"])) == [("1300", D("0.00"), D("10.00")),
                                                                ("5200", D("10.00"), D("0.00"))]
    assert _books(engine) == (LOTS, (D("168"), D("840.00")))
