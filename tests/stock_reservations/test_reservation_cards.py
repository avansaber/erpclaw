"""Promising stock and freeing it back: the reserve card, the read while promised, the release card."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import approvals, masters
from erpclaw_core.common import company_ctx
from erpclaw_core.contracts import check_answer
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import stock_views as views
from erpclaw_stock import tables as t

from reservation_books import DAY, Books, figures, fresh, refused, reserve, second_store


def _read(b: Books, **fields):
    with b.engine.connect() as conn:
        out = views.list_stock(company_ctx(conn, company_id=b.company), views.ListStock(**fields))
    check_answer(views.LIST_STOCK, out)  # the amounts stand in the order of the text, as the door asks
    return out


def test_reserve_read_and_release_round_trip(engine):
    b = fresh(engine)
    card = approvals.propose(b.engine, REGISTRY.contracts["reserve_stock"],
                             {"item": "Widget", "quantity": "40", "purpose": "Job 12"},
                             company_id=b.company)
    assert card.status == "card", (card.status, card.text)
    assert figures(card)["Item"] == ["40"]
    assert figures(card)["Free after"] == ["60"]
    assert {line[0]: line[1] for line in card.card["lines"]}["Purpose"] == "Job 12"
    assert card.card["books"] == ["Nothing is posted. Stock stays where it is."]
    assert card.card["filled_in"] == [
        {"field": "warehouse", "value": "Main Warehouse", "why": "default",
         "text": "Main Warehouse: you did not name a warehouse, so the default warehouse is used."}]
    out = approvals.approve(b.engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert out.data["number"].startswith("RSV-") and out.data["number"].endswith("-00001")
    number = out.data["number"]

    held = _read(b, item="Widget")
    assert held.data == {"count": 1, "page": 1}
    assert [(a.what, a.of, a.value) for a in held.amounts] == [
        ("on_hand", "Widget @ Main Warehouse", "100"),
        ("reserved", "Widget @ Main Warehouse", "40"),
        ("available", "Widget @ Main Warehouse", "60"),
        ("value", "Widget @ Main Warehouse", "1200.00"),
        ("on_hand", "TOTAL", "100"),
        ("value", "TOTAL", "1200.00"),
        ("average_cost", "TOTAL", "12.00")]

    free = approvals.propose(b.engine, REGISTRY.contracts["release_reservation"],
                             {"reservation": number}, company_id=b.company)
    assert free.status == "card", (free.status, free.text)
    assert figures(free)["Freed"] == ["40"]
    assert figures(free)["Free after"] == ["100"]
    assert free.card.get("filled_in", []) == []
    done = approvals.approve(b.engine, free.approval_id, free.digest)
    assert done.status == "committed", (done.status, done.text)
    assert done.data == {"number": number}

    again = _read(b, item="Widget")
    assert [(a.what, a.of, a.value) for a in again.amounts] == [
        ("on_hand", "Widget @ Main Warehouse", "100"),
        ("reserved", "Widget @ Main Warehouse", "0"),
        ("available", "Widget @ Main Warehouse", "100"),
        ("value", "Widget @ Main Warehouse", "1200.00"),
        ("on_hand", "TOTAL", "100"),
        ("value", "TOTAL", "1200.00"),
        ("average_cost", "TOTAL", "12.00")]


def test_a_second_reserve_fits_what_the_first_left(engine):
    b = fresh(engine)
    _, first = reserve(b, item="Widget", quantity="60", purpose="Job 1")
    assert first.status == "committed", first.text
    _, second = reserve(b, item="Widget", quantity="40", purpose="Job 2")
    assert second.status == "committed", second.text
    assert second.data["number"].endswith("-00002")
    held = _read(b, item="Widget")
    assert [(a.what, a.value) for a in held.amounts if a.of == "Widget @ Main Warehouse"] == [
        ("on_hand", "100"), ("reserved", "100"), ("available", "0"), ("value", "1200.00")]


def test_two_approvals_cannot_promise_the_same_units(engine):
    b = fresh(engine)
    first = approvals.propose(b.engine, REGISTRY.contracts["reserve_stock"],
                              {"item": "Widget", "quantity": "60", "purpose": "Job 1"},
                              company_id=b.company)
    second = approvals.propose(b.engine, REGISTRY.contracts["reserve_stock"],
                               {"item": "Widget", "quantity": "60", "purpose": "Job 2"},
                               company_id=b.company)
    assert approvals.approve(b.engine, first.approval_id, first.digest).status == "committed"
    out = approvals.approve(b.engine, second.approval_id, second.digest)
    assert out.status != "committed", out.text
    held = _read(b, item="Widget")
    assert [(a.what, a.value) for a in held.amounts if a.of == "Widget @ Main Warehouse"] == [
        ("on_hand", "100"), ("reserved", "60"), ("available", "40"), ("value", "1200.00")]


def test_a_reserve_above_free_is_refused_with_the_free_figure(engine):
    b = fresh(engine)
    _, out = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    assert out.status == "committed", out.text
    caught = refused(b, "reserve_stock", {"item": "Widget", "quantity": "70", "purpose": "Job 13"})
    assert caught.code == "reservation_short"
    assert "60" in str(caught) and caught.data["free"] == "60"


def test_a_named_warehouse_is_used_with_no_filled_in(engine):
    b = fresh(engine)
    second_store(b)
    b.receive("Widget", "Leeds", "30", "12.00", DAY)
    card = approvals.propose(b.engine, REGISTRY.contracts["reserve_stock"],
                             {"item": "Widget", "warehouse": "Leeds", "quantity": "10",
                              "purpose": "Job 12"}, company_id=b.company)
    assert card.status == "card", (card.status, card.text)
    assert card.card.get("filled_in", []) == []
    assert figures(card)["Free after"] == ["20"]
    assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"
    held = _read(b, item="Widget")
    assert [(a.what, a.of, a.value) for a in held.amounts] == [
        ("on_hand", "Widget @ Main Warehouse", "100"),
        ("reserved", "Widget @ Main Warehouse", "0"),
        ("available", "Widget @ Main Warehouse", "100"),
        ("value", "Widget @ Main Warehouse", "1200.00"),
        ("on_hand", "Widget @ Leeds", "30"),
        ("reserved", "Widget @ Leeds", "10"),
        ("available", "Widget @ Leeds", "20"),
        ("value", "Widget @ Leeds", "360.00"),
        ("on_hand", "TOTAL", "130"),
        ("value", "TOTAL", "1560.00"),
        ("average_cost", "TOTAL", "12.00")]


def test_an_omitted_warehouse_with_no_default_asks(engine):
    b = Books(engine, "No Default Co")
    b.warehouse("Main Warehouse", b.stock_account("1131", "Raw Materials"))
    second_store(b)
    b.customer("Acme Corporation")
    b.item("Widget", "20.00")
    b.receive("Widget", "Main Warehouse", "100", "12.00", DAY)
    caught = refused(b, "reserve_stock", {"item": "Widget", "quantity": "10", "purpose": "Job 12"})
    assert caught.code == "warehouse_ambiguous"
    assert caught.options == ["Main Warehouse", "Leeds"]


def test_a_reserve_with_no_warehouse_at_all_refuses(engine):
    b = Books(engine, "No Store Co")
    b.customer("Acme Corporation")
    b.item("Widget", "20.00")
    caught = refused(b, "reserve_stock", {"item": "Widget", "quantity": "10", "purpose": "Job 12"})
    assert caught.code == "no_warehouse"


def test_an_unknown_warehouse_refuses_with_the_warehouses_as_choices(engine):
    b = fresh(engine)
    caught = refused(b, "reserve_stock", {"item": "Widget", "warehouse": "Nowhere", "quantity": "10",
                                          "purpose": "Job 12"})
    assert caught.code == "warehouse_unknown"
    assert {c["label"] for c in caught.data["choices"]} == {"Main Warehouse"}


def test_a_service_item_cannot_be_reserved(engine):
    b = fresh(engine)
    with b.engine.begin() as conn:
        masters.create_item(company_ctx(conn, company_id=b.company), "Fitting", Decimal("5.00"))
    caught = refused(b, "reserve_stock", {"item": "Fitting", "quantity": "10", "purpose": "Job 12"})
    assert caught.code == "item_not_stock"


def test_quantities_outside_plain_amounts_refuse(engine):
    b = fresh(engine)
    for bad in ("0", "0.00", "-3", "ten", "10.00001"):
        caught = refused(b, "reserve_stock", {"item": "Widget", "quantity": bad, "purpose": "Job 12"})
        assert caught.code == "bad_amount", bad


def test_a_reserve_with_order_and_wanted_date_shows_them(engine):
    b = fresh(engine)
    b.run("create_sales_order", customer="Acme Corporation",
          items=[{"item": "Widget", "quantity": 10}], delivery_date="2026-11-30")
    card = approvals.propose(b.engine, REGISTRY.contracts["reserve_stock"],
                             {"item": "Widget", "quantity": "10", "purpose": "Job 12",
                              "order": "SO-2026-00001", "wanted_date": "2026-12-01"},
                             company_id=b.company)
    assert card.status == "card", (card.status, card.text)
    lines = {line[0]: line[1] for line in card.card["lines"]}
    assert lines["Order"] == "SO-2026-00001"
    assert lines["Wanted date"] == "2026-12-01"
    out = approvals.approve(b.engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    with b.engine.connect() as conn:
        row = dict(conn.execute(select(t.reservation).where(
            t.reservation.c.company_id == b.company,
            t.reservation.c.number == out.data["number"])).mappings().one())
    assert (row["order_number"], row["wanted_date"].isoformat(), row["purpose"]) == (
        "SO-2026-00001", "2026-12-01", "Job 12")
