"""What an open-order card refuses, and what such an order refuses after it: more delivered before the move
than ordered, an old number used twice, a card after the move is signed off, and a change or a cancel of an
order with goods delivered before the move."""
from __future__ import annotations

from datetime import date

from sqlalchemy import func, select

from erpclaw_sales import tables as t

from open_order_books import ACTION, books, listed, open_order, refused, run  # noqa: F401


def _orders(b) -> int:
    with b.engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(t.order).where(
            t.order.c.company_id == b.company)).scalar_one()


def test_more_delivered_before_the_move_than_ordered_is_refused(books):
    b = books
    caught = refused(b, ACTION, open_order(
        "Acme Corporation", [{"item": "Copper Wire", "quantity": "2", "delivered_before_move": "5"}], "OLD-300"))
    assert caught.code == "pre_move_exceeds_order", caught.message
    assert "Copper Wire" in caught.message
    assert caught.data.get("field") == "items.0.delivered_before_move", caught.data
    assert _orders(b) == 0


def test_a_pre_move_order_refuses_change_and_cancel(books):
    b = books
    run(b, ACTION, open_order(
        "Acme Corporation", [{"item": "Copper Wire", "quantity": "4", "delivered_before_move": "2"}], "OLD-301"))
    caught = refused(b, "change_sales_order", {"order": "SO-2026-00001", "delivery_date": "2026-11-30"})
    assert caught.code == "order_delivered", caught.message
    assert caught.message == "SO-2026-00001 has delivery made before the move, so it can't change."
    caught = refused(b, "cancel_sales_order", {"order": "SO-2026-00001"})
    assert caught.code == "order_delivered", caught.message
    assert caught.message == "SO-2026-00001 has delivery made before the move, so it can't be cancelled."
    row = listed(b)["rows"][0]
    assert (row["status"], row["revision"], row["delivery_date"]) == ("partly_delivered", 1, "2026-11-20")


def test_an_old_number_imports_once(books):
    b = books
    run(b, ACTION, open_order("Acme Corporation", [{"item": "Copper Wire", "quantity": "4"}], "OLD-401"))
    caught = refused(b, ACTION, open_order("Hooli", [{"item": "Circuit Board", "quantity": "1"}], "OLD-401"))
    assert caught.code == "import_ref_used", caught.message
    assert caught.message == "Open order OLD-401 is already imported as SO-2026-00001."
    assert _orders(b) == 1


def test_a_card_after_the_sign_off_is_refused(books):
    from move_in_support import plant_signoff

    b = books
    plant_signoff(b.engine, signed_on=date(2026, 2, 15))
    caught = refused(b, ACTION, open_order("Acme Corporation", [{"item": "Copper Wire", "quantity": "4"}],
                                           "OLD-501"))
    assert caught.code == "movein_signed_off", caught.message
    assert _orders(b) == 0


def test_an_unknown_customer_or_item_is_refused_by_name(books):
    b = books
    caught = refused(b, ACTION, open_order("Nobody Ltd", [{"item": "Copper Wire", "quantity": "1"}], "OLD-601"))
    assert caught.code == "customer_unknown", caught.message
    caught = refused(b, ACTION, open_order("Hooli", [{"item": "Gold Bar", "quantity": "1"}], "OLD-601"))
    assert caught.code == "item_unknown", caught.message
    assert _orders(b) == 0
