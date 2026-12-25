"""The reservation's order: only an open sales order takes one, and a cancelled order frees its own."""
from __future__ import annotations

from erpclaw_core import approvals
from erpclaw_core.common import company_ctx
from erpclaw_core.contracts import check_answer
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import stock_views as views

from reservation_books import figures, fresh, refused, release, reserve


def _read(b, **fields):
    with b.engine.connect() as conn:
        out = views.list_stock(company_ctx(conn, company_id=b.company), views.ListStock(**fields))
    check_answer(views.LIST_STOCK, out)  # the amounts stand in the order of the text, as the door asks
    return out


def _order(b, quantity: int = 10) -> str:
    _, out = b.run("create_sales_order", customer="Acme Corporation",
                   items=[{"item": "Widget", "quantity": quantity}], delivery_date="2026-11-30")
    assert out.status == "committed", out.text
    return out.data["number"]


def _complete(b, order: str) -> None:
    _, delivered = b.run("deliver_order", order=order)
    assert delivered.status == "committed", delivered.text
    _, invoiced = b.run("create_invoice", customer="Acme Corporation", order=order)
    assert invoiced.status == "committed", invoiced.text


def test_an_unknown_order_refuses(engine):
    b = fresh(engine)
    caught = refused(b, "reserve_stock", {"item": "Widget", "quantity": "10", "purpose": "Job 12",
                                          "order": "SO-2026-00999"})
    assert caught.code == "order_unknown"


def test_a_cancelled_order_refuses(engine):
    b = fresh(engine)
    order = _order(b)
    _, out = b.run("cancel_sales_order", order=order)
    assert out.status == "committed", out.text
    caught = refused(b, "reserve_stock", {"item": "Widget", "quantity": "10", "purpose": "Job 12",
                                          "order": order})
    assert caught.code == "order_closed"
    assert caught.data == {"order": order, "status": "cancelled"}


def test_a_completed_order_refuses(engine):
    b = fresh(engine)
    order = _order(b)
    _complete(b, order)
    caught = refused(b, "reserve_stock", {"item": "Widget", "quantity": "10", "purpose": "Job 12",
                                          "order": order})
    assert caught.code == "order_closed"
    assert caught.data == {"order": order, "status": "completed"}


def test_the_free_check_runs_before_the_order_check(engine):
    b = fresh(engine)
    caught = refused(b, "reserve_stock", {"item": "Widget", "quantity": "200", "purpose": "Job 12",
                                          "order": "SO-2026-00999"})
    assert caught.code == "reservation_short"


def test_an_order_number_meets_without_case_and_is_kept_canonical(engine):
    b = fresh(engine)
    order = _order(b)
    card = approvals.propose(b.engine, REGISTRY.contracts["reserve_stock"],
                             {"item": "Widget", "quantity": "10", "purpose": "Job 12",
                              "order": order.lower()}, company_id=b.company)
    assert card.status == "card", (card.status, card.text)
    assert {line[0]: line[1] for line in card.card["lines"]}["Order"] == order
    assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"


def test_a_cancelled_order_frees_its_reservation(engine):
    b = fresh(engine)
    order = _order(b)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12", order=order)
    assert made.status == "committed", made.text
    assert [(a.what, a.value) for a in _read(b, item="Widget").amounts
            if a.of == "Widget @ Main Warehouse"] == [
        ("on_hand", "100"), ("reserved", "40"), ("available", "60"), ("value", "1200.00")]
    _, out = b.run("cancel_sales_order", order=order)
    assert out.status == "committed", out.text
    assert [(a.what, a.value) for a in _read(b, item="Widget").amounts
            if a.of == "Widget @ Main Warehouse"] == [
        ("on_hand", "100"), ("reserved", "0"), ("available", "100"), ("value", "1200.00")]
    caught = refused(b, "release_reservation", {"reservation": made.data["number"]})
    assert caught.code == "reservation_closed"


def test_a_completed_order_keeps_its_reservation(engine):
    b = fresh(engine)
    order = _order(b)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12", order=order)
    assert made.status == "committed", made.text
    _complete(b, order)
    assert [(a.what, a.value) for a in _read(b, item="Widget").amounts
            if a.of == "Widget @ Main Warehouse"] == [
        ("on_hand", "90"), ("reserved", "40"), ("available", "50"), ("value", "1080.00")]
    assert figures(approvals.propose(
        b.engine, REGISTRY.contracts["release_reservation"],
        {"reservation": made.data["number"]}, company_id=b.company))["Free after"] == ["90"]
    _, out = release(b, reservation=made.data["number"])
    assert out.status == "committed", out.text
