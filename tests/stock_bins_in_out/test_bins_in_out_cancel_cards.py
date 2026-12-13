"""The purchase receipt cancel card and the sales invoice cancel card say, in stock's own words, where the
goods go outside bins, when bins of the warehouse hold the item. The receipt cancel takes goods out, so they
leave stock outside bins and the bins keep what they hold. The invoice cancel brings goods back, so they go
back to stock outside bins. Where no bin holds the item, neither card says anything of bins, and the reverse
preview that feeds both cards carries the row only then."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from bins_in_out_books import approved, books, card, lines, places, received

from erpclaw_core.plugins import call_service
from erpclaw_purchases.order_tables import purchase_receipt

D = Decimal
BACK = "The goods go back to stock outside bins."
LEAVE = "The goods leave stock outside bins; the bins keep what they hold."


def _right_before(shown, label: str, following: str) -> None:
    rows = shown.card["lines"]
    at = next(i for i, row in enumerate(rows) if row[0] == label)
    assert rows[at + 1][0] == following


def _right_after(shown, label: str, preceding: str) -> None:
    rows = shown.card["lines"]
    at = next(i for i, row in enumerate(rows) if row[0] == label)
    assert rows[at - 1][0] == preceding


def test_a_receipt_cancel_card_says_the_goods_leave_outside_bins(engine):
    b = books(engine, ("A-01", "100"))
    number = received(b, "10")
    assert b.head("Widget", "Main Warehouse") == (D(110), D("1320.00"))
    assert places(b, "Widget") == {"A-01": D(100), "B-01": D(0), "unassigned": D(10)}
    shown = card(b, "cancel_purchase_receipt", receipt=number)
    assert lines(shown, "Bins") == [["Bins", LEAVE]]
    assert lines(shown, "Total") == [["Total", "120.00 USD"]]
    _right_before(shown, "Bins", "Total")
    approved(b, "cancel_purchase_receipt", receipt=number)
    assert b.head("Widget", "Main Warehouse") == (D(100), D("1200.00"))
    assert places(b, "Widget") == {"A-01": D(100), "B-01": D(0), "unassigned": D(0)}
    b.verify()


def test_an_invoice_cancel_card_says_the_goods_go_back_outside_bins(engine):
    b = books(engine, ("A-01", "60"))
    _, out = approved(b, "create_invoice", customer="Acme Corporation",
                      items=[{"item": "Widget", "quantity": "5", "rate": "20.00"}])
    assert b.head("Widget", "Main Warehouse") == (D(95), D("1140.00"))
    assert places(b, "Widget") == {"A-01": D(60), "B-01": D(0), "unassigned": D(35)}
    shown = card(b, "cancel_invoice", invoice=out.data["number"])
    assert lines(shown, "Widget") == [
        ["Widget", "Main Warehouse: restore 5 unit, value 60.00 USD; afterward 100 unit, value 1,200.00 USD"]]
    assert lines(shown, "Bins") == [["Bins", BACK]]
    _right_after(shown, "Bins", "Widget")
    approved(b, "cancel_invoice", invoice=out.data["number"])
    assert b.head("Widget", "Main Warehouse") == (D(100), D("1200.00"))
    assert places(b, "Widget") == {"A-01": D(60), "B-01": D(0), "unassigned": D(40)}
    b.verify()


def test_cancel_cards_say_nothing_of_bins_where_no_bin_holds_the_item(engine):
    b = books(engine)
    number = received(b, "10")
    shown = card(b, "cancel_purchase_receipt", receipt=number)
    assert lines(shown, "Bins") == []
    _, out = approved(b, "create_invoice", customer="Acme Corporation",
                      items=[{"item": "Widget", "quantity": "5", "rate": "20.00"}])
    shown = card(b, "cancel_invoice", invoice=out.data["number"])
    assert lines(shown, "Bins") == []


def _preview_reverse(b, number: str) -> dict:
    with b.engine.connect() as conn:
        row = conn.execute(select(purchase_receipt).where(
            purchase_receipt.c.company_id == b.company,
            purchase_receipt.c.number == number)).mappings().one()
        return call_service(b.ctx(conn), "purchases", "stock.preview_reverse", {
            "original": {"voucher_type": "purchase_receipt", "voucher": row["id"]},
            "reversal_date": row["receipt_date"].isoformat()})


def test_the_reverse_preview_gives_the_bins_row_only_where_bins_hold_the_item(engine):
    b = books(engine, ("A-01", "100"))
    number = received(b, "10")
    out = _preview_reverse(b, number)
    assert out["card_rows"] == [{"label": "Bins", "value": LEAVE}]

    b = books(engine)
    number = received(b, "10")
    out = _preview_reverse(b, number)
    assert "card_rows" not in out
    assert set(out) == {"mirror_entries", "contribution", "read_set"}
