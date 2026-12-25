"""Approved visits use the normal taxed invoice and stock path."""
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.accounts import find_account
from erpclaw_core.common import company_ctx
from erpclaw_core.db import metadata
from erpclaw_core.masters import find_customer, find_item

from tests.make_invoice import maker_plugin
from tests.maintenance.scenarios import (
    LABOUR, PART, approve, ask, equipment, post_visit, propose, read, record_visit, refuse, save, visit_stock,
)
from tests.service_plugins import install


def on_hand(engine, item="Copper Wire"):
    stock = ask(engine, "list_stock", item=item)
    assert stock["kind"] == "read", stock
    return Decimal(next(row["value"] for row in stock["amounts"] if row["what"] == "on_hand" and row["of"] == "TOTAL"))


def legs(posted):
    return sorted((line["account"], Decimal(line["amount"]) if line["side"] == "debit" else 0,
                   Decimal(line["amount"]) if line["side"] == "credit" else 0)
                  for posting in posted["ledger"] for line in posting["lines"])


def test_billed_visit_taxes_parts_and_issues_once(engine, monkeypatch):
    """Tests 1 and 2: the same Sales lines give the same posting, with one stock exit and no wages."""
    number = equipment(engine)["number"]
    visit_stock(engine)
    save(engine, "add_account", number="4200", name="Consulting", parent="4000")
    save(engine, "add_tax_rate", name="VAT", kind="sale", rate="10")
    part = PART | {"quantity": "4"}
    visit = record_visit(engine, number, parts=[part])
    card = propose(engine, "bill_service_visit", visit=visit, posting_date="2026-10-26",
                   parts=[{"rate": "28.00", "taxes": ["VAT"]}], labour=LABOUR)
    assert [row for row in card["rows"] if row["label"] == "Tax"] == [
        {"label": "Tax", "value": "VAT on 112.00 = 11.20", "amounts": ["112.00", "11.20"]},
    ]
    assert [row["value"] for row in card["rows"] if row["label"] == "Parts cost"] == ["72.00 USD"]
    assert sorted(row["text"] for row in card["books"] if row["text"].startswith(("1300 ", "5100 "))) == [
        "1300 Inventory: credit 72.00 USD",
        "5100 Cost of Goods Sold: debit 72.00 USD",
    ]
    billed = approve(engine, card)
    assert billed["kind"] == "posted", billed
    repeat = approve(engine, card)
    assert (repeat["kind"], repeat["data"], repeat["text"]) == ("posted", billed["data"], billed["text"])
    assert billed["data"]["total"] == "173.20"
    assert legs(billed) == [
        ("1200", Decimal("173.20"), 0), ("1300", 0, Decimal("72.00")), ("2210", 0, Decimal("11.20")),
        ("4100", 0, Decimal("112.00")), ("4200", 0, Decimal("50.00")), ("5100", Decimal("72.00"), 0),
    ]
    assert on_hand(engine) == 56
    info = read(engine, "get_service_visit", visit=visit)
    assert info["minutes"] == 90 and info["work_done"] == "Replaced the wiring"
    assert "person" not in info and "pay_rate" not in info
    assert info["invoice_number"] == billed["data"]["invoice_number"]
    line = metadata.tables["sales_invoice_line"]
    with engine.connect() as conn:
        assert conn.execute(select(line.c.note).where(
            line.c.invoice_id == billed["data"]["invoice_id"], line.c.line_no == 2)).scalar_one() == "Labour 90 minutes"
    refuse(engine, "bill_service_visit", "maint_visit_billed", visit=visit, labour=LABOUR)
    refuse(engine, "issue_service_visit_parts", "maint_visit_billed", visit=visit)
    assert on_hand(engine) == 56
    switch_off = propose(engine, "switch_off_plugin", plugin="maintenance")
    assert [row["value"] for row in switch_off["rows"] if row["label"] == "Open work"] == ["None."]

    # The invoice tool takes item lines. The Sales service also takes the very same account line as the visit.
    install(monkeypatch, engine, maker_plugin.maker(with_check=False))
    warehouse = metadata.tables["stock_warehouse"].c
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        customer = find_customer(ctx, "Hooli")
        item = find_item(ctx, "Copper Wire")
        account = find_account(ctx, "4200")
        warehouse_id = conn.execute(select(warehouse.id).where(
            warehouse.company_id == ctx.company_id, warehouse.name == "Main Warehouse")).scalar_one()
    manual = post_visit(engine, maker_plugin.CARD, invoices=[{
        "customer_id": customer["id"], "posting_date": "2026-10-26", "lines": [
            {"item_id": item["id"], "quantity": "4", "rate": "28.00", "taxes": ["VAT"],
             "warehouse_id": warehouse_id},
            {"account_id": account["id"], "amount": "50.00", "note": "Labour 90 minutes"},
        ],
    }])
    assert manual["data"]["outs"][0]["total"] == billed["data"]["total"]
    assert legs(manual) == legs(billed)
    assert on_hand(engine) == 52

    public = propose(engine, "create_invoice", customer="Hooli", items=[{
        "item": "Copper Wire", "quantity": "4", "rate": "28.00", "taxes": ["VAT"],
        "warehouse": "Main Warehouse",
    }])
    assert [row["value"] for row in public["rows"] if row["label"] == "Tax"] == ["VAT on 112.00 = 11.20"]
    sold = approve(engine, public)
    assert sold["kind"] == "posted" and sold["data"]["total"] == "123.20", sold
    assert legs(sold) == [
        ("1200", Decimal("123.20"), 0), ("1300", 0, Decimal("72.00")), ("2210", 0, Decimal("11.20")),
        ("4100", 0, Decimal("112.00")), ("5100", Decimal("72.00"), 0),
    ]
    assert on_hand(engine) == 48


def test_bill_twenty_parts_and_labour(engine):
    """A visit at the part limit can bill every part and the labour line on one invoice."""
    number = equipment(engine)["number"]
    visit_stock(engine)
    save(engine, "add_account", number="4200", name="Consulting", parent="4000")
    visit = record_visit(engine, number, parts=[PART | {"quantity": "1"}] * 20)
    billed = post_visit(engine, "bill_service_visit", replay=True, visit=visit, labour=LABOUR)
    assert billed["data"]["total"] == "610.00" and on_hand(engine) == 40
    line = metadata.tables["sales_invoice_line"]
    with engine.connect() as conn:
        notes = conn.execute(select(line.c.note).where(line.c.invoice_id == billed["data"]["invoice_id"])
                             .order_by(line.c.line_no)).scalars().all()
    assert len(notes) == 21 and notes[-1] == "Labour 90 minutes"


def test_financial_cards_use_the_current_warehouse_name(engine):
    """Bills and warranty issues show the current name of the stock source sealed by the card."""
    number = equipment(engine)["number"]
    save(engine, "add_item", name="Valve", price="12.00", unit="each", kind="stock", valuation_method="fifo")
    save(engine, "add_supplier", name="Elm Bearing Foundry")
    post_visit(engine, "record_goods_received", supplier="Elm Bearing Foundry", warehouse="Main Warehouse",
               settlement="still_owed", lines=[{"item": "Valve", "quantity": "6", "rate": "18.00"}])
    part = {"item": "Valve", "quantity": "2", "warehouse": "Main Warehouse"}
    billed_visit = record_visit(engine, number, parts=[part])
    issued_visit = record_visit(engine, number, parts=[part])
    old_bill = propose(engine, "bill_service_visit", visit=billed_visit)
    old_issue = propose(engine, "issue_service_visit_parts", visit=issued_visit)

    save(engine, "change_warehouse", warehouse="Main Warehouse", name="East Depot")
    save(engine, "add_warehouse", name="Main Warehouse")
    bill = approve(engine, old_bill)
    assert bill["kind"] == "card" and bill["replaces"], bill
    assert [row["value"] for row in bill["rows"] if row["label"] == "Valve"] == ["2 at 12.00 USD from East Depot"]
    assert approve(engine, bill)["kind"] == "posted"

    issue = approve(engine, old_issue)
    assert issue["kind"] == "card" and issue["replaces"], issue
    assert [row["value"] for row in issue["rows"] if row["label"] == "Valve"] == [
        "2 from East Depot, cost 36.00 USD",
    ]
    assert approve(engine, issue)["kind"] == "posted"
    assert on_hand(engine, "Valve") == 2
    for visit in (billed_visit, issued_visit):
        saved = ask(engine, "get_service_visit", visit=visit)
        assert saved["data"]["parts"][0]["warehouse"] == "Main Warehouse"
        assert "2 Valve from Main Warehouse" in saved["text"]


def test_serial_lot_warehouse_and_barcode_parts(engine):
    """Test 3: a billed visit issues the saved warehouse, lot and serial and resolves item barcodes."""
    number = equipment(engine)["number"]
    save(engine, "add_warehouse", name="Parts Warehouse")
    save(engine, "add_supplier", name="Elm Bearing Foundry")
    for name, marks in (("Filter", {"lot_tracked": True, "lot_required_on": "both"}),
                        ("Pump", {"serial_tracked": True}), ("Clamp", {})):
        save(engine, "add_item", name=name, price="28.00", unit="each", kind="stock", valuation_method="fifo", **marks)
    post_visit(engine, "record_goods_received", supplier="Elm Bearing Foundry", warehouse="Parts Warehouse",
               settlement="still_owed", lines=[
                   {"item": "Filter", "quantity": "8", "rate": "18.00", "lot": "Filter-Lot-100"},
                   {"item": "Pump", "quantity": "1", "rate": "18.00", "first_serial": "P-100", "serial_count": 1},
                   {"item": "Clamp", "quantity": "3", "rate": "18.00"},
               ])
    save(engine, "add_bin", warehouse="Parts Warehouse", code="A-01")
    save(engine, "add_barcode", code="label-rack", bin="A-01", warehouse="Parts Warehouse")
    save(engine, "add_barcode", code="clamp-stock", item="Clamp")
    warehouse = {"warehouse": "Parts Warehouse"}
    refuse(engine, "record_service_visit", "maint_barcode_is_bin", equipment=number, date="2026-10-26",
           minutes=0, work_done="Inspection", parts=[{"scanned_code": "label-rack", "quantity": "1", **warehouse}])
    assert read(engine, "list_service_visits")["count"] == 0
    visit = record_visit(engine, number, parts=[
        {"item": "Filter", "quantity": "2", "lot": "Filter-Lot-100", **warehouse},
        {"item": "Pump", "quantity": "1", "serial": "P-100", **warehouse},
        {"scanned_code": "clamp-stock", "quantity": "1", **warehouse},
    ])
    card = propose(engine, "bill_service_visit", visit=visit)
    assert [row for row in card["rows"] if row["label"] in {"Filter", "Pump", "Clamp"}] == [
        {"label": "Filter", "value": "2 at 28.00 USD from Parts Warehouse, lot Filter-Lot-100",
         "amounts": ["2", "28.00"]},
        {"label": "Pump", "value": "1 at 28.00 USD from Parts Warehouse, serial P-100",
         "amounts": ["1", "28.00"]},
        {"label": "Clamp", "value": "1 at 28.00 USD from Parts Warehouse", "amounts": ["1", "28.00"]},
    ]
    posted = approve(engine, card)
    assert posted["kind"] == "posted", posted
    billed = posted["data"]
    info = read(engine, "get_service_visit", visit=visit)
    assert info["invoice_id"] == billed["invoice_id"]
    assert [(p["item"], p["lot"], p["serial"], p["warehouse"]) for p in info["parts"]] == [
        ("Filter", "Filter-Lot-100", None, "Parts Warehouse"), ("Pump", None, "P-100", "Parts Warehouse"),
        ("Clamp", None, None, "Parts Warehouse"),
    ]
    trace = ask(engine, "trace_lot", lot="Filter-Lot-100")
    assert trace["data"]["balance"] == "6" and billed["invoice_number"] in trace["text"]
    serial = read(engine, "get_serial", serial="P-100")
    assert serial["status"] == "sold" and serial["warehouse"] == "Parts Warehouse"
    assert read(engine, "list_service_visits", customer="Hooli", status="billed", equipment=number)["rows"][0][
        "part_count"] == 3


def test_tags_reach_the_invoice_lines(engine):
    """Test 4: the bill card and posting show the same department for parts and labour income."""
    number = equipment(engine)["number"]
    visit_stock(engine)
    save(engine, "add_account", number="4200", name="Consulting", parent="4000")
    save(engine, "add_dimension_kind", name="Department")
    save(engine, "add_dimension_value", kind="Department", name="Field service")
    visit = record_visit(engine, number, parts=[PART])
    card = propose(engine, "bill_service_visit", visit=visit, labour=LABOUR,
                   dimensions={"department": "field service"})
    assert [(row["label"], row["value"]) for row in card["rows"]
            if row["label"] in {"Copper Wire", "Labour 90 minutes"}] == [
        ("Copper Wire", "2 at 28.00 USD from Main Warehouse (Department: Field service)"),
        ("Labour 90 minutes", "50.00 USD (Department: Field service)"),
    ]
    assert {row["text"] for row in card["books"] if row["text"].startswith(("4100 ", "4200 "))} == {
        "4100 Sales: credit 56.00 USD", "4200 Consulting: credit 50.00 USD",
    }
    posted = approve(engine, card)
    assert posted["kind"] == "posted", posted
    bill = posted["data"]
    lines = read(engine, "list_tagged_lines", kind="Department", value="Field service")["lines"]
    assert {(line["account"], line["credit"], line["tags"])
            for line in lines if line["voucher"] == bill["invoice_number"]} == {
        ("4100", "56.00", "Department: Field service"), ("4200", "50.00", "Department: Field service"),
    }
