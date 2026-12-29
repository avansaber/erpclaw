"""Cancellation, schedules and refusal paths for service visits."""
from datetime import date
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import inspect

from erpclaw_core import administration, approvals, door, migrate
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY

from tests.maintenance.scenarios import (
    LABOUR, PART, approve, equipment, post_visit, propose, read, record_visit, refuse, save, schedule, visit_fields,
    visit_stock, warranty_parts,
)
from tests.maintenance.test_service_visit_billing import legs, on_hand
from tests.maintenance.test_preventive_due_work import due, maintenance_runtime


def assert_warranty_cost(engine, day, cost):
    report = read(engine, "get_report", report="profit_and_loss", basis="cash",
                  period={"kind": "from_to", "start": day, "end": day})
    assert (report["basis"], report["currency"]) == ("cash", "USD")
    assert [row["amount"] for row in report["rows"] if row["number"] == "5100"] == [cost]
    assert Decimal(report["expense_total"]) == Decimal(cost)
    assert Decimal(report["profit"]) == -Decimal(cost)


@pytest.mark.postgres_only("more than one person in one books file")
def test_cancel_paths(engine, maintenance_runtime, monkeypatch):
    """Test 7: recorded visits, warranty issues and billed visits follow their own cancellation paths."""
    with engine.begin() as conn:
        administration.add_principal(conn, "Visit Approver", ["view", "draft", "approve", "post"],
                                     [company_ctx(conn).company_id])
    engine = maintenance_runtime
    approver = door.person(engine, "Visit Approver")
    number = equipment(engine)["number"]
    recorded = record_visit(engine, number)
    plain = approvals.propose(engine, REGISTRY.contracts["cancel_service_visit"], {"visit": recorded},
                              principal=approver, date_source={"not_applicable": True},
                              owner_words=f"Cancel service visit {recorded}.")
    assert plain.card["books"] == ["Nothing is posted to the ledger."]
    assert dict(plain.card["lines"])["Date source"] == "No date applies: cancelling this visit posts nothing."
    done = door.approve(engine, plain.approval_id, plain.digest, approver)
    assert done["kind"] == "posted" and done["ledger"] == [] and done["data"]["status"] == "cancelled", done
    visit_stock(engine)
    save(engine, "add_account", number="4200", name="Consulting", parent="4000")
    for labour, issue_day, return_day in ((False, "2026-10-26", "2026-10-27"),
                                         (True, "2026-10-28", "2026-10-29")):
        monkeypatch.setenv("ERPCLAW_TODAY", issue_day)
        visit = record_visit(engine, number, date=issue_day, parts=[PART])
        post_visit(engine, "issue_service_visit_parts", visit=visit)
        assert_warranty_cost(engine, issue_day, "36.00")
        if labour:
            bill = post_visit(engine, "bill_service_visit", visit=visit, parts=[], labour=LABOUR)["data"]
            assert bill["invoice_number"] in refuse(engine, "cancel_service_visit", "maint_visit_billed", visit=visit)
            post_visit(engine, "cancel_invoice", invoice=bill["invoice_number"])
        assert on_hand(engine) == 58
        monkeypatch.setenv("ERPCLAW_TODAY", return_day)
        card = propose(engine, "cancel_service_visit", visit=visit)
        assert card["books"] == [
            {"text": "Return the issued parts to stock.", "amount": None},
            {"text": "5100 Cost of Goods Sold: credit 36.00 USD", "amount": "36.00"},
            {"text": "1300 Inventory: debit 36.00 USD", "amount": "36.00"},
        ]
        denied = door.approve(engine, card["card_id"], card["digest"], approver)
        assert (denied["kind"], denied.get("code")) == ("refusal", "forbidden"), denied
        assert on_hand(engine) == 58
        assert read(engine, "get_service_visit", visit=visit)["status"] == ("billed" if labour else "issued")
        cancel = approve(engine, card)
        assert cancel["kind"] == "posted", cancel
        repeat = approve(engine, card)
        assert (repeat["kind"], repeat["data"], repeat["text"]) == ("posted", cancel["data"], cancel["text"])
        assert legs(cancel) == [("1300", 36, 0), ("5100", 0, 36)]
        assert_warranty_cost(engine, return_day, "-36.00")
        assert_warranty_cost(engine, issue_day, "36.00")
        assert on_hand(engine) == 60
    visit = record_visit(engine, number, date="2026-10-29", parts=[PART])
    bill = post_visit(engine, "bill_service_visit", visit=visit)["data"]
    assert bill["invoice_number"] in refuse(engine, "cancel_service_visit", "maint_visit_billed", visit=visit)
    post_visit(engine, "cancel_invoice", invoice=bill["invoice_number"])
    assert on_hand(engine) == 60
    assert save(engine, "cancel_service_visit", replay=True, visit=visit)["status"] == "cancelled"
    refuse(engine, "cancel_service_visit", "maint_visit_cancelled", visit=visit)


def test_cancel_returns_a_zero_cost_warranty_issue(maintenance_runtime):
    """A fractional warranty issue and its return can move stock without a ledger posting."""
    engine = maintenance_runtime
    number = equipment(engine)["number"]
    part = warranty_parts(engine)
    save(engine, "add_account", number="4200", name="Consulting", parent="4000")
    visit = record_visit(engine, number, parts=[part])

    issued = post_visit(engine, "issue_service_visit_parts", replay=True, visit=visit)
    assert issued["data"]["total"] == "0.00" and issued["data"]["issue_posting_id"] is None
    assert legs(issued) == []
    assert on_hand(engine, "Seal cord") == Decimal("0.875")
    assert read(engine, "get_service_visit", visit=visit)["status"] == "issued"
    refuse(engine, "issue_service_visit_parts", "maint_visit_already_issued", visit=visit)
    refuse(engine, "bill_service_visit", "maint_visit_issued", visit=visit, labour=LABOUR)

    bill = post_visit(engine, "bill_service_visit", visit=visit, parts=[], labour=LABOUR)["data"]
    assert on_hand(engine, "Seal cord") == Decimal("0.875")
    assert bill["invoice_number"] in refuse(engine, "cancel_service_visit", "maint_visit_billed", visit=visit)
    post_visit(engine, "cancel_invoice", invoice=bill["invoice_number"])
    card = propose(engine, "cancel_service_visit", visit=visit)
    assert card["books"] == [
        {"text": "Return the issued parts to stock.", "amount": None},
        {"text": "Nothing is posted to the ledger.", "amount": None},
    ]
    cancelled = approve(engine, card)
    assert cancelled["kind"] == "posted", cancelled
    assert cancelled["data"]["status"] == "cancelled" and legs(cancelled) == []
    repeat = approve(engine, card)
    assert (repeat["kind"], repeat["data"], repeat["text"]) == ("posted", cancelled["data"], cancelled["text"])
    assert on_hand(engine, "Seal cord") == Decimal("1")
    refuse(engine, "cancel_service_visit", "maint_visit_cancelled", visit=visit)


def test_a_visit_on_a_schedule_moves_the_due_date(maintenance_runtime, monkeypatch):
    """Test 8: cancellation restores a schedule only while its visit is still last."""
    engine = maintenance_runtime
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-02")
    number = equipment(engine)["number"]
    plan = schedule(engine, number)["number"]
    first = record_visit(engine, number, schedule=plan, date="2026-11-01")
    rows = read(engine, "list_preventive_schedules")["rows"]
    assert (rows[0]["next_due"], rows[0]["last_visit"]) == ("2026-12-01", first)
    assert due(engine, date(2026, 11, 2))["count"] == 0
    card = propose(engine, "cancel_service_visit", visit=first)
    assert [(row["label"], row["value"]) for row in card["rows"]
            if row["label"] in {"Schedule", "Restore next due date"}] == [
        ("Schedule", plan),
        ("Restore next due date", "2026-11-01"),
    ]
    cancelled = approve(engine, card)
    assert cancelled["kind"] == "posted" and cancelled["ledger"] == [], cancelled
    assert cancelled["data"]["status"] == "cancelled"
    rows = read(engine, "list_preventive_schedules")["rows"]
    assert (rows[0]["number"], rows[0]["next_due"], rows[0]["last_visit"]) == (plan, "2026-11-01", None)
    assert due(engine, date(2026, 11, 2))["count"] == 1
    earlier = record_visit(engine, number, schedule=plan, date="2026-11-01")
    later = record_visit(engine, number, schedule=plan, date="2026-11-02")
    save(engine, "cancel_service_visit", visit=earlier)
    rows = read(engine, "list_preventive_schedules")["rows"]
    assert (rows[0]["next_due"], rows[0]["last_visit"]) == ("2026-12-02", later)


def test_visit_refusals(engine):
    """Test 9: invalid dates, time, barcodes and requests leave no visits."""
    number = equipment(engine)["number"]
    request = save(engine, "record_maintenance_request", equipment=number, customer="Hooli", subject="Wiring")["number"]
    other = equipment(engine, name="Other pump")["number"]
    for code, fields in [
        ("maint_bad_date", {"date": "2026-11-02"}),
        ("maint_bad_minutes", {"minutes": "1.5"}),
        ("maint_unknown_barcode", {"parts": [{"scanned_code": "missing", "quantity": "1",
                                            "warehouse": "Main Warehouse"}]}),
        ("maint_equipment_request", {"equipment": other, "request": request}),
    ]:
        refuse(engine, "record_service_visit", code, **visit_fields(number, **fields))
    save(engine, "close_maintenance_request", request=request, status="closed")
    refuse(engine, "record_service_visit", "maint_request_closed", **visit_fields(number, request=request))
    assert read(engine, "list_service_visits")["rows"] == []


@pytest.mark.postgres_only("the downgrade of an app takes a table lock and reads the isolation level, which a file books run does not have")
def test_visit_records_stop_a_downgrade(engine):
    """A downgrade of the maintenance records is refused while visits exist."""
    number = equipment(engine)["number"]
    record_visit(engine, number)
    with pytest.raises(RuntimeError, match="Service visit records exist"), engine.begin() as conn:
        command.downgrade(migrate.config(conn), "maint_0001_records")
    with engine.connect() as conn:
        assert all(inspect(conn).has_table(table) for table in ("maint_visit", "maint_visit_part"))
