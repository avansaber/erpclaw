"""Freeing reservations back: in part and in full, and what can never be freed."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_core.contracts import check_answer
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import stock_views as views
from erpclaw_stock import tables as t

from reservation_books import DAY, figures, fresh, refused, release, reserve


def _read(b, **fields):
    with b.engine.connect() as conn:
        out = views.list_stock(company_ctx(conn, company_id=b.company), views.ListStock(**fields))
    check_answer(views.LIST_STOCK, out)  # the amounts stand in the order of the text, as the door asks
    return out


def _pair_figures(b):
    return [(a.what, a.value) for a in _read(b, item="Widget").amounts
            if a.of == "Widget @ Main Warehouse"]


def test_release_in_part_then_in_full(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    number = made.data["number"]
    card = approvals.propose(b.engine, REGISTRY.contracts["release_reservation"],
                             {"reservation": number, "quantity": "15"}, company_id=b.company)
    assert card.status == "card", (card.status, card.text)
    assert figures(card)["Freed"] == ["15"]
    assert figures(card)["Free after"] == ["75"]
    assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"
    assert _pair_figures(b) == [("on_hand", "100"), ("reserved", "25"), ("available", "75"),
                                ("value", "1200.00")]
    rest = approvals.propose(b.engine, REGISTRY.contracts["release_reservation"],
                             {"reservation": number}, company_id=b.company)
    assert figures(rest)["Freed"] == ["25"]
    assert figures(rest)["Free after"] == ["100"]
    out = approvals.approve(b.engine, rest.approval_id, rest.digest)
    assert out.status == "committed", (out.status, out.text)
    assert out.data == {"number": number}
    assert _pair_figures(b) == [("on_hand", "100"), ("reserved", "0"), ("available", "100"),
                                ("value", "1200.00")]


def test_a_release_above_the_open_rest_refuses_with_what_is_open(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    _, out = release(b, reservation=made.data["number"], quantity="15")
    assert out.status == "committed", out.text
    caught = refused(b, "release_reservation",
                     {"reservation": made.data["number"], "quantity": "30"})
    assert caught.code == "bad_amount"
    assert caught.data == {"reservation": made.data["number"], "open": "25", "asked": "30"}


def test_a_release_with_nothing_open_refuses(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="10", purpose="Job 12")
    _, out = release(b, reservation=made.data["number"])
    assert out.status == "committed", out.text
    caught = refused(b, "release_reservation", {"reservation": made.data["number"]})
    assert caught.code == "reservation_closed"


def test_an_unknown_reservation_refuses(engine):
    b = fresh(engine)
    caught = refused(b, "release_reservation", {"reservation": "RSV-2026-00999"})
    assert caught.code == "reservation_unknown"


def test_bad_release_quantities_refuse(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="10", purpose="Job 12")
    for bad in ("0", "-2", "ten"):
        caught = refused(b, "release_reservation",
                         {"reservation": made.data["number"], "quantity": bad})
        assert caught.code == "bad_amount", bad


def _use_row(b, reservation_number: str, qty: str) -> str:
    """One use of the reservation against a sale's issue entry, as the issue path writes it: the
    sale goes through its own card, and only the use row is placed by hand."""
    _, sold = b.run("create_invoice", customer="Acme Corporation",
                    items=[{"item": "Widget", "quantity": qty, "rate": "20.00"}])
    assert sold.status == "committed", sold.text
    with b.engine.begin() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        reservation = conn.execute(select(t.reservation.c.id).where(
            t.reservation.c.company_id == b.company,
            t.reservation.c.number == reservation_number)).scalar_one()
        entry = conn.execute(select(t.entry.c.id).where(
            t.entry.c.company_id == b.company, t.entry.c.direction == "out",
            t.entry.c.voucher_type == "sales_invoice").order_by(t.entry.c.seq.desc()).limit(1))
        entry_id = entry.scalar_one()
        conn.execute(t.reservation_use.insert().values(
            id=new_id(), company_id=b.company, reservation_id=reservation, entry_id=entry_id,
            qty=qty, created_at=now()))
        return entry_id


def test_used_stock_is_freed_by_nothing_on_this_card(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    _use_row(b, made.data["number"], "25")
    card = approvals.propose(b.engine, REGISTRY.contracts["release_reservation"],
                             {"reservation": made.data["number"]}, company_id=b.company)
    assert figures(card)["Freed"] == ["15"]
    assert figures(card)["Free after"] == ["75"]
    caught = refused(b, "release_reservation",
                     {"reservation": made.data["number"], "quantity": "20"})
    assert caught.code == "bad_amount"
    assert caught.data["open"] == "15"
    _, out = release(b, reservation=made.data["number"])
    assert out.status == "committed", out.text
    assert _pair_figures(b) == [("on_hand", "75"), ("reserved", "0"), ("available", "75"),
                                ("value", "900.00")]


def test_a_reversed_issue_frees_its_use_again(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    entry_id = _use_row(b, made.data["number"], "25")
    with b.engine.begin() as conn:
        row = dict(conn.execute(select(t.entry).where(t.entry.c.id == entry_id)).mappings().one())
        following = conn.execute(select(t.entry.c.seq).where(
            t.entry.c.company_id == b.company, t.entry.c.item_id == row["item_id"],
            t.entry.c.warehouse_id == row["warehouse_id"]).order_by(
            t.entry.c.seq.desc()).limit(1)).scalar_one() + 1
        conn.execute(t.entry.insert().values(
            id=new_id(), company_id=b.company, item_id=row["item_id"],
            warehouse_id=row["warehouse_id"], currency=row["currency"], posting_date=DAY, seq=following,
            direction="in", qty=row["qty"], value=row["value"], qty_after=row["qty_after"],
            value_after=row["value_after"], voucher_type="stock_receipt",
            voucher_id=f"rev-{new_id()[:8]}", line_no=1, reverses_entry_id=entry_id,
            created_at=now()))
    card = approvals.propose(b.engine, REGISTRY.contracts["release_reservation"],
                             {"reservation": made.data["number"]}, company_id=b.company)
    assert figures(card)["Freed"] == ["40"]
