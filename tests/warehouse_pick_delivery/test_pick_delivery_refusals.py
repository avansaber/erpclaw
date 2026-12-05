"""What a confirm and a picked delivery refuse: a pick list that does not exist, one already confirmed, done or
cancelled; a delivery with a pick of another order, one not confirmed yet, or lines that do not match the pick. And
a delivery whose last step fails leaves nothing written: no delivery, no stock moved, the bin and the pick as they
were."""
from __future__ import annotations

from decimal import Decimal

import pytest

from pick_delivery_books import (DAY, approved, bin_stock, binned, card, confirm, deliver, deliveries, fresh,
                                 ledger_lines, order, pick, pick_row, refused)

from erpclaw_core import approvals
from erpclaw_core.common import Refusal
from erpclaw_sales import stock_sales


def test_a_confirm_names_a_list_that_is_open(engine):
    b = fresh(engine)
    number = order(b, "Acme Corporation", ("Widget", "20"))
    assert refused(b, "confirm_pick", {"pick": "PK-2026-00009"}).code == "pick_unknown"
    pick(b, number)
    confirm(b, "PK-2026-00001")
    again = refused(b, "confirm_pick", {"pick": "PK-2026-00001"})
    assert again.code == "pick_already_picked"
    deliver(b, number, pick="PK-2026-00001")
    done = refused(b, "confirm_pick", {"pick": "PK-2026-00001"})
    assert done.code == "pick_already_done" and "PK-2026-00001" in done.args[0]
    approved(b, "cancel_pick_list", pick=pick(b, order(b, "Hooli", ("Widget", "5")))[1].data["number"])
    assert refused(b, "confirm_pick", {"pick": "PK-2026-00002"}).code == "pick_cancelled"


def test_a_delivery_with_a_pick_of_another_order_is_refused(engine):
    b = fresh(engine)
    acme = order(b, "Acme Corporation", ("Widget", "20"))
    hooli = order(b, "Hooli", ("Widget", "20"))
    pick(b, acme)
    confirm(b, "PK-2026-00001")
    other = refused(b, "deliver_order", {"order": hooli, "pick": "PK-2026-00001"})
    assert other.code == "pick_other_order" and acme in other.args[0]
    assert deliveries(b) == 0
    assert pick_row(b, "PK-2026-00001")["status"] == "picked"


def test_a_pick_is_delivered_once_and_only_when_confirmed(engine):
    b = fresh(engine)
    number = order(b, "Acme Corporation", ("Widget", "20"))
    assert refused(b, "deliver_order", {"order": number, "pick": "PK-2026-00001"}).code == "pick_unknown"
    pick(b, number)
    assert refused(b, "deliver_order", {"order": number, "pick": "PK-2026-00001"}).code == "pick_not_picked"
    confirm(b, "PK-2026-00001")
    deliver(b, number, pick="PK-2026-00001")
    assert refused(b, "deliver_order", {"order": number, "pick": "PK-2026-00001"}).code == "pick_already_done"
    assert deliveries(b) == 1


@pytest.mark.parametrize("items, field", [
    ([{"item": "Widget", "quantity": "15"}], None),
    ([{"item": "Gizmo", "quantity": "20"}], "items.0.item"),
    ([{"item": "Widget", "quantity": "20", "warehouse": "Leeds"}], "items.0.warehouse"),
    ([{"item": "Widget", "quantity": "20", "lot": "L-1"}], "items.0.lot"),
])
def test_named_lines_must_match_the_pick(engine, items, field):
    b = fresh(engine)
    b.item("Gizmo", "60.00")
    b.receive("Gizmo", "Main Warehouse", "10", "40.00", DAY)
    number = order(b, "Acme Corporation", ("Widget", "20"), ("Gizmo", "5"))
    pick(b, number, lines=[{"item": "Widget", "quantity": "20"}])
    confirm(b, "PK-2026-00001")
    wrong = refused(b, "deliver_order", {"order": number, "pick": "PK-2026-00001", "items": items})
    assert wrong.code == "pick_mismatch"
    assert wrong.data.get("field") == field
    assert deliveries(b) == 0


def test_a_failure_after_the_issue_leaves_nothing_written(engine, monkeypatch):
    b = binned(engine)
    number = order(b, "Acme Corporation", ("Widget", "50"))
    pick(b, number)
    confirm(b, "PK-2026-00001")
    before = ledger_lines(b)
    shown = card(b, "deliver_order", order=number, pick="PK-2026-00001")
    real = stock_sales.warehouse_service

    def failing(ctx, service, **inp):
        if service == "finish_pick":
            raise Refusal("The pick list could not be finished.", "pick_changed")
        return real(ctx, service, **inp)

    monkeypatch.setattr(stock_sales, "warehouse_service", failing)
    out = approvals.approve(b.engine, shown.approval_id, shown.digest)
    assert out.status != "committed"
    assert deliveries(b) == 0 and ledger_lines(b) == before
    assert b.head("Widget", "Main Warehouse") == (Decimal(100), Decimal("1200.00"))
    assert bin_stock(b) == [("bin_qty", "Main Warehouse | A-01 | Widget", "100")]
    row = pick_row(b, "PK-2026-00001")
    assert (row["status"], row["delivery_id"]) == ("picked", None)
