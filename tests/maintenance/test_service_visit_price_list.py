"""A visit billed to a customer on a price list bills the parts at that list's rate unless a rate is said, and
the card shows the rate the invoice takes."""
from sqlalchemy import select

from erpclaw_core.db import metadata

from tests.maintenance.scenarios import LABOUR, PART, approve, equipment, propose, record_visit, save, visit_stock


def _part_rate(engine, invoice_id):
    line = metadata.tables["sales_invoice_line"]
    with engine.connect() as conn:
        return str(conn.execute(select(line.c.rate).where(
            line.c.invoice_id == invoice_id, line.c.line_no == 1)).scalar_one())


def test_visit_parts_are_billed_at_the_list_rate_of_the_customer(engine):
    number = equipment(engine)["number"]
    visit_stock(engine)
    save(engine, "add_account", number="4200", name="Consulting", parent="4000")
    save(engine, "set_item_price", price_list="Trade", item="Copper Wire", rate="25.00")
    save(engine, "set_customer_price_list", customer="Hooli", price_list="Trade")
    visit = record_visit(engine, number, parts=[PART | {"quantity": "4"}])
    card = propose(engine, "bill_service_visit", visit=visit, posting_date="2026-10-26", labour=LABOUR)
    part_row = [row["value"] for row in card["rows"] if row["label"] == "Copper Wire"]
    assert part_row and part_row[0].startswith("4 at 25.00 USD from ")
    billed = approve(engine, card)
    assert billed["kind"] == "posted", billed
    assert billed["data"]["total"] == "150.00"
    assert _part_rate(engine, billed["data"]["invoice_id"]) == "25.00"
