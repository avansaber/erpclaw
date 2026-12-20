"""Warranty issues and approval races through the door."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.maintenance.scenarios import (
    LABOUR, PART, approve, ask, equipment, post_visit, propose, read, record_visit, refuse, save, visit_card, visit_stock,
)
from tests.maintenance.test_service_visit_billing import legs, on_hand
from tests.test_moves_money import money_snapshot


@pytest.mark.parametrize("method", ["moving_average", "fifo"])
def test_warranty_parts_issue_once_and_bill_labour_only(engine, method):
    """Test 5: either stock valuation posts one warranty issue and permits a labour-only invoice."""
    number = equipment(engine)["number"]
    visit_stock(engine, method)
    save(engine, "add_account", number="4200", name="Consulting", parent="4000")
    visit = record_visit(engine, number, parts=[PART])
    refuse(engine, "bill_service_visit", "maint_visit_parts_pending", visit=visit, parts=[], labour=LABOUR)
    card = propose(engine, "issue_service_visit_parts", visit=visit)
    assert card["books"] == [
        {"text": "5100 Cost of Goods Sold: debit 36.00 USD", "amount": "36.00"},
        {"text": "1300 Inventory: credit 36.00 USD", "amount": "36.00"},
    ]
    issue = approve(engine, card)
    assert issue["kind"] == "posted", issue
    repeat = approve(engine, card)
    assert (repeat["kind"], repeat["data"], repeat["text"]) == ("posted", issue["data"], issue["text"])
    assert legs(issue) == [("1300", 0, 36), ("5100", 36, 0)]
    assert on_hand(engine) == 58
    assert visit in ask(engine, "list_transactions", account="5100")["text"]
    assert "cancel the service visit" in refuse(
        engine, "recategorize_transaction", "document_has_undo", voucher=visit, line=1, account="6300")
    assert read(engine, "get_service_visit", visit=visit)["issue_posting_id"] == issue["data"]["issue_posting_id"]
    refuse(engine, "issue_service_visit_parts", "maint_visit_already_issued", visit=visit)
    refuse(engine, "bill_service_visit", "maint_visit_issued", visit=visit, labour=LABOUR)
    billed = post_visit(engine, "bill_service_visit", visit=visit, parts=[], labour=LABOUR)
    assert legs(billed) == [("1200", 50, 0), ("4200", 0, 50)]
    assert on_hand(engine) == 58


def test_preview_writes_nothing(engine):
    """Test 6: recording leaves stock and ledger unchanged, and competing cards move stock at most once."""
    number = equipment(engine)["number"]
    visit_stock(engine)
    before_record = money_snapshot(engine)
    stock_before_record = on_hand(engine)
    card = visit_card(engine, number, parts=[PART])
    assert card["books"] == [
        {"text": "Records the visit without moving stock or posting to the ledger.", "amount": None},
    ]
    out = approve(engine, card)
    assert out["kind"] == "posted", out
    visit = out["data"]["number"]
    assert on_hand(engine) == stock_before_record == 60
    assert money_snapshot(engine) == before_record
    other = record_visit(engine, number, parts=[PART | {"quantity": "60"}])
    before = money_snapshot(engine)
    saved = read(engine, "get_service_visit", visit=visit)
    bill = propose(engine, "bill_service_visit", visit=visit)
    issue = propose(engine, "issue_service_visit_parts", visit=visit)
    refuse(engine, "record_service_visit", "insufficient_stock", equipment=number, date="2026-10-26",
           minutes=0, work_done="Inspection", parts=[PART | {"quantity": "61"}])
    assert money_snapshot(engine) == before
    assert read(engine, "get_service_visit", visit=visit) == saved
    for draft, label, value in ((bill, "Total", "56.00 USD"), (issue, "Parts cost", "36.00 USD")):
        assert any(row["label"] == label and row["value"] == value for row in draft["rows"])
    with ThreadPoolExecutor(max_workers=2) as workers:
        posted = list(workers.map(lambda card: approve(engine, card), [bill, issue]))
    assert sum(result["kind"] == "posted" for result in posted) == 1, posted
    assert approve(engine, card)["data"] == out["data"]
    assert on_hand(engine) == 58
    after = money_snapshot(engine)
    for action in ("bill_service_visit", "issue_service_visit_parts"):
        refuse(engine, action, "insufficient_stock", visit=other)
    assert money_snapshot(engine) == after


def test_stock_and_sales_can_be_off(base_books):
    """Test 6: when both apps are off, saved parts remain readable and part-free visits can be recorded."""
    engine = base_books
    number = equipment(engine)["number"]
    part = {"item": "Valve", "quantity": "2", "warehouse": "Main Warehouse"}
    save(engine, "add_item", name="Valve", price="12.00", unit="each", kind="stock", valuation_method="fifo")
    save(engine, "add_supplier", name="Elm Bearing Foundry")
    order = save(engine, "create_purchase_order", supplier="Elm Bearing Foundry", delivery_date="2026-10-26",
                 lines=[{"item": "Valve", "quantity": "2", "rate": "8.00"}])["number"]
    post_visit(engine, "receive_purchase_order", order=order, warehouse="Main Warehouse",
               lines=[{"item": "Valve", "received": "2"}])
    another = record_visit(engine, number, parts=[part])
    assert read(engine, "get_service_visit", visit=another)["parts"][0]["warehouse"] == "Main Warehouse"
    for app in ("pos", "shop_link", "sales_documents", "payments", "warehouse", "sales", "manufacturing"):
        save(engine, "switch_off_plugin", plugin=app)
    bill = ask(engine, "bill_service_visit", visit=another)
    assert (bill["kind"], bill["next_fields"]) == ("switch_on", {"plugin": "sales"})
    save(engine, "switch_off_plugin", plugin="stock")
    saved = ask(engine, "get_service_visit", visit=another)
    assert saved["kind"] == "read"
    assert saved["data"]["parts"] == [
        {"line_no": 1, "item": "Valve", "quantity": "2", "warehouse": "Main Warehouse", "lot": None, "serial": None},
    ]
    assert "2 Valve from Main Warehouse" in saved["text"]
    record = ask(engine, "record_service_visit", equipment=number, date="2026-10-26", minutes=0,
                 work_done="Inspection", parts=[part])
    assert (record["kind"], record["next_fields"]) == ("switch_on", {"plugin": "stock"})
    part_free = record_visit(engine, number)
    assert read(engine, "get_service_visit", visit=part_free)["parts"] == []
