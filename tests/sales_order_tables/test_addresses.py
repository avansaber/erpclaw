"""The address readers by kind: one text, the shipping row, and the kind argument."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core.common import company_ctx, new_id
from erpclaw_sales import (SetBillingAddress, _billing_plan, billing_by_key, commit_billing_address,
                           preview_billing_address, read_set_billing_address)
from erpclaw_sales.addresses import address_text, customer_address, shipping_row

from sales_order_tables_books import Books


def test_address_text_joins_the_set_parts():
    full = {"address_line1": "1 Main St", "address_line2": "Apt 2", "city": "Pune",
            "postcode": "411001", "country": "IN"}
    assert address_text(full) == "1 Main St, Apt 2, Pune, 411001, IN"
    without_second = {"address_line1": "9 Warehouse Avenue", "address_line2": None,
                      "city": "Shelbyville", "postcode": "54321", "country": "US"}
    assert address_text(without_second) == "9 Warehouse Avenue, Shelbyville, 54321, US"
    line_only = {"address_line1": "1 Main St", "address_line2": None, "city": None,
                 "postcode": None, "country": None}
    assert address_text(line_only) == "1 Main St"


def test_shipping_row_is_none_until_set(engine):
    b = Books(engine, "Ship Read Co")
    cust_id = b.customer("Acme Corporation")
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        assert shipping_row(ctx, cust_id) is None
    _, ba = b.run("set_billing_address", customer="Acme Corporation", address_line1="1 Main St",
                  city="Pune", country="IN")
    assert ba.status == "committed", ba.text
    with engine.begin() as conn:
        conn.execute(customer_address.insert().values(
            id=new_id(), company_id=b.company, customer_id=cust_id, kind="shipping",
            address_line1="9 Dock Rd", city="Mumbai", country="IN"))
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        row = shipping_row(ctx, cust_id)
        assert row is not None and row["kind"] == "shipping"
        assert row["address_line1"] == "9 Dock Rd"
        assert address_text(row) == "9 Dock Rd, Mumbai, IN"


def test_billing_plan_reads_each_kind(engine):
    b = Books(engine, "Kind Plan Co")
    cust_id = b.customer("Acme Corporation")
    _, ba = b.run("set_billing_address", customer="Acme Corporation", address_line1="1 Main St",
                  city="Pune", country="IN")
    assert ba.status == "committed", ba.text
    with engine.begin() as conn:
        conn.execute(customer_address.insert().values(
            id=new_id(), company_id=b.company, customer_id=cust_id, kind="shipping",
            address_line1="9 Dock Rd", city="Mumbai", country="IN"))
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        _, stored, resolved = _billing_plan(ctx, SetBillingAddress(customer="Acme Corporation"))
        assert stored is not None and stored["kind"] == "billing"
        assert resolved["address_line1"] == "1 Main St"
        _, stored, resolved = _billing_plan(ctx, SetBillingAddress(customer="Acme Corporation"),
                                            kind="shipping")
        assert stored is not None and stored["kind"] == "shipping"
        assert resolved["address_line1"] == "9 Dock Rd"


def test_preview_read_set_commit_and_replay_take_a_kind(engine):
    b = Books(engine, "Kind Write Co")
    cust_id = b.customer("Acme Corporation")
    _, ba = b.run("set_billing_address", customer="Acme Corporation", address_line1="1 Main St",
                  city="Pune", country="IN")
    assert ba.status == "committed", ba.text
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        shown = preview_billing_address(ctx, SetBillingAddress(customer="Acme Corporation",
                                                               address_line1="9 Dock Rd",
                                                               city="Mumbai", country="IN"),
                                        kind="shipping")
        assert "shipping" in shown.card.title
        shown_billing = preview_billing_address(ctx, SetBillingAddress(customer="Acme Corporation"))
        assert "billing" in shown_billing.card.title
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        out = commit_billing_address(ctx, SetBillingAddress(customer="Acme Corporation",
                                                            address_line1="9 Dock Rd",
                                                            city="Mumbai", country="IN"),
                                     new_id(), kind="shipping")
        assert out.text == "Saved the shipping address of Acme Corporation."
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        rows = read_set_billing_address(ctx, SetBillingAddress(customer="Acme Corporation"),
                                        kind="shipping")
        ship_id = conn.execute(select(customer_address.c.id).where(
            customer_address.c.company_id == b.company,
            customer_address.c.customer_id == cust_id,
            customer_address.c.kind == "shipping")).scalar_one()
        assert ("sales_customer_address", ship_id) in rows
        card, done = b.run("set_billing_address", customer="Acme Corporation", city="Pune")
        assert done.status == "committed", done.text
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        found = billing_by_key(ctx, card.operation_key, kind="shipping")
        assert found is not None and found.data["customer"] == "Acme Corporation"
        assert billing_by_key(ctx, "no-such-key", kind="shipping") is None
