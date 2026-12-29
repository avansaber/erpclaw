"""Equipment and request cards, and their visibility in the books."""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from alembic import command
from sqlalchemy import inspect, select

from erpclaw_core import approvals, db, door, migrate, models as m, setup
from erpclaw_core.catalogue import catalogue
from erpclaw_core.plugins import REGISTRY

from conftest import drop_everything, empty_books
from tests.maintenance.scenarios import (
    NO_MONEY_SCENARIOS, approve, ask, equipment, propose, read, record_visit, refuse, save, schedule,
)
from tests.support.books import picture


@pytest.mark.parametrize(("action", "date_source"), [
    ("add_equipment", "No date applies: saving equipment posts nothing."),
    ("change_equipment", "No date applies: saving equipment posts nothing."),
    ("record_maintenance_request", "No date applies: saving a service request posts nothing."),
    ("close_maintenance_request", "No date applies: saving a service request posts nothing."),
    ("add_preventive_schedule", "No date applies: saving a preventive schedule posts nothing."),
    ("change_preventive_schedule", "No date applies: saving a preventive schedule posts nothing."),
    ("cancel_service_visit", "No date applies: cancelling this visit posts nothing."),
])
def test_approved_record_card_posts_nothing(request, engine, action, date_source):
    if action == "cancel_service_visit":
        visit = record_visit(engine, equipment(engine)["number"])
        fields, words = {"visit": visit}, f"Cancel service visit {visit}."
        book_text = "Nothing is posted to the ledger."
    else:
        fields, words = NO_MONEY_SCENARIOS[action](request, engine)
        book_text = "Nothing is posted."
    tables = {"posting", "posting_chain_head", "ledger_entry", *REGISTRY.plugins["stock"].manifest.owned_tables}
    before = picture(engine)

    owner = door.person(engine)
    card = approvals.propose(engine, REGISTRY.contracts[action], fields, principal=owner,
                             date_source={"not_applicable": True}, owner_words=words)
    assert dict(card.card["lines"])["Date source"] == date_source
    assert card.card["books"] == [book_text]
    result = door.approve(engine, card.approval_id, card.digest, owner)
    assert result["kind"] == "posted", result
    assert result["ledger"] == []

    after = picture(engine)
    assert {name: after[name] for name in tables} == {name: before[name] for name in tables}


def stock_item(engine, name, **marks):
    save(engine, "add_item", name=name, price="250.00", unit="each", kind="stock",
         valuation_method="fifo", **marks)


def test_equipment_with_a_sold_serial(engine):
    """Test 1: an invoice sells the serial, and competing equipment cards cannot both save it."""
    stock_item(engine, "Pump", serial_tracked=True)
    save(engine, "add_supplier", name="Elm Bearing Foundry")
    save_receipt = propose(engine, "record_goods_received", supplier="Elm Bearing Foundry",
                           lines=[{"item": "Pump", "quantity": "3", "rate": "180.00",
                                   "first_serial": "P-101", "serial_count": 3}],
                           warehouse="Main Warehouse", settlement="still_owed")
    assert approve(engine, save_receipt)["kind"] == "posted"
    sale = propose(engine, "create_invoice", customer="Hooli",
                   items=[{"item": "Pump", "quantity": "1", "serial": "P-102", "warehouse": "Main Warehouse"}])
    assert approve(engine, sale)["kind"] == "posted"
    assert read(engine, "get_serial", serial="P-102")["status"] == "sold"

    fields = {"name": "Loading bay pump", "customer": "Hooli", "item": "Pump", "serial": "P-102"}
    first = equipment(engine, replay=True, **fields)
    number = first["number"]
    assert number == "EQ-2026-00001"
    assert read(engine, "list_equipment")["rows"] == [{"number": number, **fields, "active": True}]
    assert refuse(engine, "add_equipment", "maint_duplicate_serial", **fields) == (
        "Pump with serial P-102 already has an equipment record.")
    save(engine, "change_equipment", replay=True, equipment=number, serial="P-102", note="Original unit")
    stale = propose(engine, "change_equipment", equipment=number, name="Pump by the loading door")
    save(engine, "change_equipment", equipment=number, active=False)
    assert approve(engine, stale)["kind"] != "posted"

    cards = [propose(engine, "add_equipment", **(fields | {"name": name}))
             for name in ("Replacement pump", "Spare pump")]
    barrier = Barrier(2)

    def accept(card):
        barrier.wait(timeout=10)
        return approve(engine, card)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(accept, cards))
    posted = [out["data"] for out in results if out["kind"] == "posted"]
    assert len(posted) == 1, results
    rejected = next(out for out in results if out["kind"] != "posted")
    assert rejected["code"] == "maint_duplicate_serial", rejected
    assert posted[0]["number"] == "EQ-2026-00002"
    refuse(engine, "change_equipment", "maint_duplicate_serial", equipment=number, active=True)
    assert [row["number"] for row in read(engine, "list_equipment", customer="Hooli", active=True)["rows"]] == [
        "EQ-2026-00002"]
    assert [row["number"] for row in read(engine, "list_equipment", active=False)["rows"]] == [number]
    assert read(engine, "list_equipment", customer="hooli")["rows"] == []
    third = equipment(engine, serial="001", item="Pump")
    assert third["number"] == "EQ-2026-00003" and third["serial"] == "001"


def test_serial_refusals(engine):
    """Test 2: invalid serials, items and customers never create equipment."""
    stock_item(engine, "Bolt")
    fields = {"name": "Bench fixture", "customer": "Hooli", "serial": "001"}
    assert refuse(engine, "add_equipment", "maint_item_not_serial_tracked", item="Bolt", **fields) == (
        "Bolt is not tracked by serial number.")
    refuse(engine, "add_equipment", "maint_serial_no_item", **fields)
    refuse(engine, "add_equipment", "maint_unknown_item", item="Missing fixture", **fields)
    refuse(engine, "add_equipment", "customer_unknown", name="Bench fixture", customer="Missing customer")
    assert read(engine, "list_equipment")["rows"] == []


def test_request_lifecycle(engine):
    """Test 3: equipment ownership, stale approvals, repeat approval and terminal requests."""
    number = equipment(engine)["number"]
    fields = {"subject": "Pump leaks", "customer": "Hooli", "equipment": number, "due_date": "2026-11-04"}
    stale = propose(engine, "record_maintenance_request", **fields)
    save(engine, "change_equipment", equipment=number, note="Moved near the door")
    assert approve(engine, stale)["kind"] != "posted"
    assert read(engine, "list_maintenance_requests")["rows"] == []
    refuse(engine, "record_maintenance_request", "maint_equipment_customer",
           **(fields | {"customer": "Acme Corporation"}))
    refuse(engine, "record_maintenance_request", "maint_unknown_equipment",
           **(fields | {"equipment": "EQ-2026-90000"}))
    request = save(engine, "record_maintenance_request", replay=True, note="Leak at the seal", **fields)
    assert request["number"] == "MRQ-2026-00001"
    assert read(engine, "list_maintenance_requests", status="open", customer="Hooli")["rows"] == [
        {"number": request["number"], **fields, "status": "open"}]
    assert read(engine, "list_maintenance_requests", customer="Acme Corporation")["rows"] == []
    pending_cancel = propose(engine, "close_maintenance_request", request=request["number"], status="cancelled")
    close = propose(engine, "close_maintenance_request", request=request["number"],
                    status="closed", note="Seal replaced")
    assert any(row["value"] == "Seal replaced" for row in close["rows"] if row["label"] == "Approval note")
    closed = approve(engine, close)["data"]
    assert approve(engine, close)["data"] == closed
    from erpclaw_maintenance.tables import request as request_table

    with engine.connect() as conn:
        saved_args = conn.execute(select(m.approval.c.args_json).where(
            m.approval.c.id == close["card_id"])).scalar_one()
        assert json.loads(saved_args)["note"] == "Seal replaced"
        assert conn.execute(select(request_table.c.note).where(
            request_table.c.number == request["number"])).scalar_one() == "Leak at the seal"
    assert closed["status"] == "closed"
    assert approve(engine, pending_cancel)["kind"] != "posted"
    assert refuse(engine, "close_maintenance_request", "maint_request_closed",
                  request=request["number"], status="closed") == (
        "Request MRQ-2026-00001 is closed; it cannot be changed again.")
    second = save(engine, "record_maintenance_request", customer="Hooli", subject="Intermittent noise")["number"]
    assert second == "MRQ-2026-00002"
    assert save(engine, "close_maintenance_request", request=second, status="cancelled")["status"] == "cancelled"
    assert read(engine, "list_maintenance_requests", status="open")["rows"] == []
    refuse(engine, "close_maintenance_request", "maint_unknown_request", request="MRQ-2026-90000", status="closed")


NAMES = ("maint_equipment", "maint_request", "maint_schedule")


def _play_the_planned_entry(engine):
    """Fresh books keep the planned area until the card turns on the app; then the records are saved."""
    setup.create_own_books(engine)
    db.mark_demo(engine, db.EVAL_MARK)
    setup_card = propose(engine, "set_up_company", name="Field Service Company", currency="USD",
                         fiscal_year_start_month=1, date_order="MDY", time_zone="UTC", books_start="2025-01-01")
    assert approve(engine, setup_card)["kind"] == "posted"
    with engine.connect() as conn:
        assert "planned.maintenance" in {row.id for row in catalogue(conn)}
    states = read(engine, "list_plugins")["rows"]
    assert [(r["title"], r["status"]) for r in states if r["name"] == "maintenance"] == [
        ("Maintenance app", "off")]
    offer = ask(engine, "add_equipment", name="Pump", customer="Hooli")
    assert offer["next_action"] == "switch_on_plugin"
    card = propose(engine, "switch_on_plugin", plugin="maintenance")
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Adds"] == (
        "Equipment records, service requests, preventive schedules and service visits. "
        "Bill visits through Sales, issue warranty parts from Stock and reverse those issues when cancelling visits."
    )
    assert rows["Connects to"] == "Nothing outside this computer."
    assert rows["What is sent"] == "Nothing."
    assert approve(engine, card)["kind"] == "posted"
    with engine.connect() as conn:
        assert "planned.maintenance" not in {row.id for row in catalogue(conn)}
    for app in ("sales_documents", "sales", "stock"):
        save(engine, "switch_off_plugin", plugin=app)
    states = {row["name"]: row["status"] for row in read(engine, "list_plugins")["rows"]}
    assert {app: states[app] for app in ("maintenance", "sales", "stock")} == {
        "maintenance": "on", "sales": "off", "stock": "off"}
    save(engine, "add_customer", name="Hooli")
    number = equipment(engine)["number"]
    save(engine, "record_maintenance_request", customer="Hooli", subject="Inspect pump", equipment=number)
    assert schedule(engine, number)["equipment"] == number


def test_the_planned_entry_stands_with_the_app_off():
    """Test 4: fresh books keep the planned area until the card turns on the app."""
    engine = empty_books()
    try:
        _play_the_planned_entry(engine)
        with engine.connect() as conn:
            assert all(inspect(conn).has_table(name) for name in NAMES)
    finally:
        drop_everything(engine)
        engine.dispose()


@pytest.mark.postgres_only("the downgrade of an app takes a table lock and reads the isolation level, which a file books run does not have")
def test_the_downgrade_refuses_while_maintenance_records_exist():
    """Test 4: with records in the books the app's tables cannot be removed."""
    engine = empty_books()
    try:
        _play_the_planned_entry(engine)
        with pytest.raises(RuntimeError, match="Maintenance records exist"), engine.begin() as conn:
            command.downgrade(migrate.config(conn), "maintenance@base")
        with engine.connect() as conn:
            assert all(inspect(conn).has_table(name) for name in NAMES)
    finally:
        drop_everything(engine)
        engine.dispose()


def test_an_unknown_serial_gets_a_warning(engine):
    """A serial no unit was received with is saved as written, with a warning on the card."""
    stock_item(engine, "Pump", serial_tracked=True)
    save(engine, "add_supplier", name="Elm Bearing Foundry")
    receipt = propose(engine, "record_goods_received", supplier="Elm Bearing Foundry",
                      lines=[{"item": "Pump", "quantity": "1", "rate": "180.00", "first_serial": "P-101",
                              "serial_count": 1}], warehouse="Main Warehouse", settlement="still_owed")
    assert approve(engine, receipt)["kind"] == "posted"
    fields = {"name": "Loading bay pump", "customer": "Hooli", "item": "Pump"}
    known = propose(engine, "add_equipment", **fields, serial="P-101")
    assert known.get("warnings", []) == []
    unknown = propose(engine, "add_equipment", **fields, serial="P-999")
    assert any("No unit of Pump was ever received with serial P-999" in w for w in unknown.get("warnings", []))
    assert approve(engine, unknown)["kind"] == "posted"
