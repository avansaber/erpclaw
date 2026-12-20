"""What the runtime login may do with prices and returns: a rate changes, a customer's list moves or clears, a
list and a return stay fixed."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from erpclaw_core import grants
from erpclaw_core.common import new_id
from erpclaw_core.db import make_engine
from erpclaw_sales import tables as sales_t

from price_return_books import Books

D = Decimal
AT = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)


def _seeded(b: Books):
    cust = b.customer("Acme Corporation")
    item = b.item("Copper Wire", "28.00")
    with b.engine.begin() as conn:
        lid = new_id()
        conn.execute(sales_t.price_list.insert().values(
            id=lid, company_id=b.company, name="Wholesale", currency="USD", created_at=AT))
        other = new_id()
        conn.execute(sales_t.price_list.insert().values(
            id=other, company_id=b.company, name="Retail", currency="USD", created_at=AT))
        pid = new_id()
        conn.execute(sales_t.item_price.insert().values(
            id=pid, company_id=b.company, price_list_id=lid, item_id=item,
            rate=D("25.00"), updated_at=AT))
        cid = new_id()
        conn.execute(sales_t.customer_price.insert().values(
            id=cid, company_id=b.company, customer_id=cust, price_list_id=lid))
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 2}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    _, dl = b.run("deliver_order", order=so.data["number"])
    assert dl.status == "committed", dl.text
    with b.engine.connect() as conn:
        delivery = dict(conn.execute(select(sales_t.delivery).where(
            sales_t.delivery.c.company_id == b.company)).mappings().one())
        line = dict(conn.execute(select(sales_t.delivery_line).where(
            sales_t.delivery_line.c.company_id == b.company)).mappings().one())
    with b.engine.begin() as conn:
        rid = new_id()
        conn.execute(sales_t.return_.insert().values(
            id=rid, company_id=b.company, number="SR-2026-00001", delivery_id=delivery["id"],
            posting_date=date(2026, 11, 15), currency="USD", total_cost=D("36.00"),
            operation_key=new_id(), created_by="owner", created_at=AT))
        conn.execute(sales_t.return_line.insert().values(
            id=new_id(), company_id=b.company, return_id=rid, line_no=1,
            delivery_line_id=line["id"], qty=D("2"), cost=D("36.00"), entry_id=new_id()))
    return {"list": lid, "other": other, "price": pid, "link": cid, "return": rid}


def _denied(rt, sql: str, params: dict) -> None:
    """The statement fails for want of the right, in a transaction of its own."""
    with rt.begin() as conn:
        with pytest.raises(DBAPIError, match="permission denied"):
            conn.execute(text(sql), params)


def _updatable(conn, role: str, table: str) -> list[str]:
    return sorted(conn.execute(text(
        "SELECT a.attname FROM pg_attribute a WHERE a.attrelid = CAST(:t AS regclass) "
        "AND a.attnum > 0 AND NOT a.attisdropped AND has_column_privilege(:r, :t, a.attname, 'UPDATE')"),
        {"r": role, "t": table}).scalars().all())


@pytest.mark.postgres_only("roles and grants")
def test_runtime_may_add_and_change_a_rate_but_never_move_or_remove_it(engine, runtime_login):
    b = Books(engine, "Rate Rights Co")
    ids = _seeded(b)
    item = b.item("Steel Rod", "9.00")
    rt = make_engine(runtime_login)
    try:
        added = new_id()
        with rt.begin() as conn:
            conn.execute(sales_t.item_price.insert().values(
                id=added, company_id=b.company, price_list_id=ids["list"], item_id=item,
                rate=D("8.00"), updated_at=AT))
        with rt.begin() as conn:  # setting a rate again updates the rate and its mark
            conn.execute(text("UPDATE sales_item_price SET rate = '26.00', updated_at = :t WHERE id = :i"),
                         {"t": AT, "i": ids["price"]})
        for column in (c.name for c in sales_t.item_price.c if c.name not in ("rate", "updated_at")):
            _denied(rt, f"UPDATE sales_item_price SET {column} = {column} WHERE id = :i", {"i": ids["price"]})
        _denied(rt, "DELETE FROM sales_item_price WHERE id = :i", {"i": ids["price"]})
        _denied(rt, "UPDATE sales_price_list SET name = 'Other' WHERE id = :i", {"i": ids["list"]})
        _denied(rt, "DELETE FROM sales_price_list WHERE id = :i", {"i": ids["other"]})
    finally:
        rt.dispose()
    with engine.connect() as conn:
        assert conn.execute(select(sales_t.item_price.c.rate).where(
            sales_t.item_price.c.id == added)).scalar_one() == D("8.00")
        assert conn.execute(select(sales_t.item_price.c.rate).where(
            sales_t.item_price.c.id == ids["price"])).scalar_one() == D("26.00")
        assert _updatable(conn, make_url(runtime_login).username, "sales_item_price") == ["rate", "updated_at"]


@pytest.mark.postgres_only("roles and grants")
def test_runtime_may_add_move_and_clear_a_link(engine, runtime_login):
    b = Books(engine, "Link Rights Co")
    ids = _seeded(b)
    cust = b.customer("Pied Piper")
    rt = make_engine(runtime_login)
    try:
        added = new_id()
        with rt.begin() as conn:
            conn.execute(sales_t.customer_price.insert().values(
                id=added, company_id=b.company, customer_id=cust, price_list_id=ids["other"]))
        with rt.begin() as conn:  # linking the customer again moves the link to the new list
            conn.execute(text("UPDATE sales_customer_price SET price_list_id = :v WHERE id = :i"),
                         {"v": ids["other"], "i": ids["link"]})
        for column in (c.name for c in sales_t.customer_price.c if c.name != "price_list_id"):
            _denied(rt, f"UPDATE sales_customer_price SET {column} = {column} WHERE id = :i", {"i": ids["link"]})
        with rt.begin() as conn:  # clearing the link removes its row
            conn.execute(text("DELETE FROM sales_customer_price WHERE id = :i"), {"i": added})
    finally:
        rt.dispose()
    with engine.connect() as conn:
        assert conn.execute(select(sales_t.customer_price.c.price_list_id).where(
            sales_t.customer_price.c.id == ids["link"])).scalar_one() == ids["other"]
        assert conn.execute(select(sales_t.customer_price.c.id).where(
            sales_t.customer_price.c.id == added)).scalar_one_or_none() is None
        assert _updatable(conn, make_url(runtime_login).username, "sales_customer_price") == ["price_list_id"]


@pytest.mark.postgres_only("roles and grants")
def test_runtime_may_not_change_a_return_or_its_lines(engine, runtime_login):
    b = Books(engine, "Return Rights Co")
    ids = _seeded(b)
    rt = make_engine(runtime_login)
    try:
        _denied(rt, "UPDATE sales_return SET total_cost = '1.00' WHERE id = :i", {"i": ids["return"]})
        _denied(rt, "DELETE FROM sales_return WHERE id = :i", {"i": ids["return"]})
        _denied(rt, "UPDATE sales_return_line SET qty = '1' WHERE return_id = :i", {"i": ids["return"]})
        _denied(rt, "DELETE FROM sales_return_line WHERE return_id = :i", {"i": ids["return"]})
    finally:
        rt.dispose()


@pytest.mark.postgres_only("roles and grants")
def test_runtime_holds_exactly_the_policy(engine, runtime_login):
    b = Books(engine, "Policy Co")
    b.customer("Acme Corporation")
    role = make_url(runtime_login).username
    with engine.connect() as conn:
        assert grants.privilege_differences(conn, role) == []
