"""A service visit that used parts with a freight: the card of the freight's undo warns that the visit can no longer
be cancelled after it, and after the undo its cancel is refused with the freight named.
"""
from __future__ import annotations

from tests.maintenance.scenarios import PART, approve, ask, equipment, post_visit, propose, record_visit, save
from tests.maintenance.test_preventive_due_work import maintenance_runtime  # noqa: F401  (the fixture)


def test_the_undo_of_a_freight_warns_for_a_visit_and_the_visit_then_cannot_be_cancelled(maintenance_runtime,
                                                                                        monkeypatch):
    engine = maintenance_runtime
    number = equipment(engine)["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-28")
    save(engine, "change_item", item="Copper Wire", name="Service Wire")
    save(engine, "add_item", name="Copper Wire", price="28.00", unit="each", kind="stock",
         valuation_method="moving_average")
    save(engine, "add_supplier", name="Elm Bearing Foundry")
    save(engine, "add_account", number="6010", name="Freight In", parent="6000")
    receipt = post_visit(engine, "record_goods_received", supplier="Elm Bearing Foundry", warehouse="Main Warehouse",
                         settlement="still_owed",
                         lines=[{"item": "Copper Wire", "quantity": "60", "rate": "18.00"}])["data"]["number"]
    bill = post_visit(engine, "record_bill", supplier="Elm Bearing Foundry",
                      lines=[{"account": "6010", "amount": "60.00"}])["data"]["number"]
    post_visit(engine, "add_landed_cost", receipts=[receipt], charge="60.00", bill=bill)
    visit = record_visit(engine, number, date="2026-10-28", parts=[PART])
    post_visit(engine, "issue_service_visit_parts", visit=visit)

    card = propose(engine, "reverse_landed_cost", landed_cost="LC-2026-00001")

    assert f"After this, {visit} can no longer be cancelled: it used parts with this freight." in card["warnings"], \
        card["warnings"]
    assert approve(engine, card)["kind"] == "posted"
    refused = ask(engine, "cancel_service_visit", visit=visit)
    assert refused["kind"] == "refusal", refused
    assert "LC-2026-00001 was undone after this visit, so the visit can no longer be cancelled." in refused["text"], \
        refused["text"]
