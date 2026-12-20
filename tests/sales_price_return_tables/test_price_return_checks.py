"""Each new key and check refuses: duplicate names, prices, links, numbers and bad figures."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from erpclaw_core.common import new_id
from erpclaw_sales import tables as sales_t

from price_return_books import Books

D = Decimal
AT = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)


def _listed(b: Books):
    cust = b.customer("Acme Corporation") if "Acme Corporation" not in b.ids else b.ids["Acme Corporation"]
    item = b.item("Copper Wire", "28.00") if "Copper Wire" not in b.ids else b.ids["Copper Wire"]
    with b.engine.begin() as conn:
        lid = new_id()
        conn.execute(sales_t.price_list.insert().values(
            id=lid, company_id=b.company, name="Wholesale", currency="USD", created_at=AT))
    return cust, item, lid


def test_a_second_list_with_the_same_name_refuses(engine):
    b = Books(engine, "Name Key Co")
    b.customer("Acme Corporation")
    with b.engine.begin() as conn:
        conn.execute(sales_t.price_list.insert().values(
            id=new_id(), company_id=b.company, name="Wholesale", currency="USD", created_at=AT))
        with pytest.raises(DBAPIError, match="(?:uq_sales_price_list_name|UNIQUE constraint failed)"):
            conn.execute(sales_t.price_list.insert().values(
                id=new_id(), company_id=b.company, name="Wholesale", currency="USD", created_at=AT))


def test_a_blank_list_name_refuses(engine):
    b = Books(engine, "Blank Name Co")
    b.customer("Acme Corporation")
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="ck_sales_price_list_name"):
            conn.execute(sales_t.price_list.insert().values(
                id=new_id(), company_id=b.company, name="   ", currency="USD", created_at=AT))


def test_a_second_price_for_one_list_and_item_refuses(engine):
    b = Books(engine, "Price Pair Co")
    _, item, lid = _listed(b)
    with b.engine.begin() as conn:
        conn.execute(sales_t.item_price.insert().values(
            id=new_id(), company_id=b.company, price_list_id=lid, item_id=item,
            rate=D("25.00"), updated_at=AT))
        with pytest.raises(DBAPIError, match="(?:uq_sales_item_price_pair|UNIQUE constraint failed)"):
            conn.execute(sales_t.item_price.insert().values(
                id=new_id(), company_id=b.company, price_list_id=lid, item_id=item,
                rate=D("26.00"), updated_at=AT))


def test_a_zero_or_negative_rate_refuses(engine):
    b = Books(engine, "Rate Sign Co")
    _, item, lid = _listed(b)
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="ck_sales_item_price_rate"):
            conn.execute(sales_t.item_price.insert().values(
                id=new_id(), company_id=b.company, price_list_id=lid, item_id=item,
                rate=D("0.00"), updated_at=AT))
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="ck_sales_item_price_rate"):
            conn.execute(sales_t.item_price.insert().values(
                id=new_id(), company_id=b.company, price_list_id=lid, item_id=item,
                rate=D("-1.00"), updated_at=AT))


def test_a_second_link_for_one_customer_refuses(engine):
    b = Books(engine, "Link Key Co")
    cust, _, lid = _listed(b)
    with b.engine.begin() as conn:
        other = new_id()
        conn.execute(sales_t.price_list.insert().values(
            id=other, company_id=b.company, name="Retail", currency="USD", created_at=AT))
        conn.execute(sales_t.customer_price.insert().values(
            id=new_id(), company_id=b.company, customer_id=cust, price_list_id=lid))
        with pytest.raises(DBAPIError, match="(?:uq_sales_customer_price_customer|UNIQUE constraint failed)"):
            conn.execute(sales_t.customer_price.insert().values(
                id=new_id(), company_id=b.company, customer_id=cust, price_list_id=other))


def _delivery(b: Books):
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 4}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    _, dl = b.run("deliver_order", order=so.data["number"])
    assert dl.status == "committed", dl.text
    with b.engine.connect() as conn:
        delivery = dict(conn.execute(select(sales_t.delivery).where(
            sales_t.delivery.c.company_id == b.company)).mappings().one())
        line = dict(conn.execute(select(sales_t.delivery_line).where(
            sales_t.delivery_line.c.company_id == b.company)).mappings().one())
    return delivery, line


def test_a_second_return_with_the_same_number_refuses(engine):
    b = Books(engine, "Return Number Co")
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    delivery, _ = _delivery(b)
    with b.engine.begin() as conn:
        conn.execute(sales_t.return_.insert().values(
            id=new_id(), company_id=b.company, number="SR-2026-00001", delivery_id=delivery["id"],
            posting_date=date(2026, 11, 15), currency="USD", total_cost=D("36.00"),
            operation_key=new_id(), created_by="owner", created_at=AT))
        with pytest.raises(DBAPIError, match="(?:uq_sales_return_number|UNIQUE constraint failed)"):
            conn.execute(sales_t.return_.insert().values(
                id=new_id(), company_id=b.company, number="SR-2026-00001", delivery_id=delivery["id"],
                posting_date=date(2026, 11, 15), currency="USD", total_cost=D("36.00"),
                operation_key=new_id(), created_by="owner", created_at=AT))


def test_a_return_line_of_zero_refuses_and_a_second_line_number_refuses(engine):
    b = Books(engine, "Return Line Co")
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    delivery, line = _delivery(b)
    rid = new_id()
    with b.engine.begin() as conn:
        conn.execute(sales_t.return_.insert().values(
            id=rid, company_id=b.company, number="SR-2026-00001", delivery_id=delivery["id"],
            posting_date=date(2026, 11, 15), currency="USD", total_cost=D("36.00"),
            operation_key=new_id(), created_by="owner", created_at=AT))
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="ck_sales_return_line_qty"):
            conn.execute(sales_t.return_line.insert().values(
                id=new_id(), company_id=b.company, return_id=rid, line_no=1,
                delivery_line_id=line["id"], qty=D("0"), cost=D("0.00"), entry_id=new_id()))
    with b.engine.begin() as conn:
        conn.execute(sales_t.return_line.insert().values(
            id=new_id(), company_id=b.company, return_id=rid, line_no=1,
            delivery_line_id=line["id"], qty=D("2"), cost=D("36.00"), entry_id=new_id()))
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="(?:uq_sales_return_line_no|UNIQUE constraint failed)"):
            conn.execute(sales_t.return_line.insert().values(
                id=new_id(), company_id=b.company, return_id=rid, line_no=1,
                delivery_line_id=line["id"], qty=D("1"), cost=D("18.00"), entry_id=new_id()))
    with b.engine.begin() as conn:
        with pytest.raises(DBAPIError, match="ck_sales_return_line_no"):
            conn.execute(sales_t.return_line.insert().values(
                id=new_id(), company_id=b.company, return_id=rid, line_no=0,
                delivery_line_id=line["id"], qty=D("1"), cost=D("18.00"), entry_id=new_id()))
