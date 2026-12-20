"""Every plugin installs on SQLite books through the schema builder.

The migrate plugin branch already builds plugin tables at their head
on SQLite. This file proves it per plugin: fresh core books,
install the plugin with its dependencies, the books check opens, the
plugin switches off and on, and one journal row still posts exact.
Plugins with a live partial index (payments, purchases, stock) also
prove the index stayed partial: live rows clash, other rows do not.

Every test runs on a local SQLite file. None needs a server.
Money stays Decimal. A float never appears.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_core.db import create_all, make_engine
from erpclaw_core.plugins import (REGISTRY, check_books, check_installed, disable_plugin, enable_plugin,
                                  enabled_plugins, install_plugin, load_plugins)
from erpclaw_core.setup import _chart_groups, insert_standard_leaves, open_year

load_plugins()

PLUGIN_NAMES = [name for name in REGISTRY.order if name != "core"]


def closure(name):
    """This plugin and its dependencies, in registry order. Dependencies first."""
    wanted = set()

    def visit(plugin_name):
        if plugin_name in wanted:
            return
        wanted.add(plugin_name)
        for dependency in REGISTRY.plugins[plugin_name].manifest.depends:
            visit(dependency)

    visit(name)
    return [plugin_name for plugin_name in REGISTRY.order if plugin_name in wanted]


def fresh_books(tmp_path):
    """Fresh core-only SQLite books with one ready company. Returns (engine, company id)."""
    engine = make_engine("sqlite:///" + str(tmp_path / "books.db"), create=True)
    create_all(engine)  # core tables only; no plugin is installed yet
    with engine.begin() as conn:
        cid = new_id()
        conn.execute(m.company.insert().values(
            id=cid, name="Test Co", functional_currency="USD", fiscal_year_start_month=1,
            date_order="MDY", status="ready", created_at=now(), time_zone="UTC"))
        _chart_groups(conn, cid)
        insert_standard_leaves(conn, cid)
        open_year(conn, cid, 2026, 1)
    return engine, cid


def post_one_journal(engine, cid):
    """One balanced journal row. Returns its chain sequence."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        bank = ledger.account_by_number(ctx, "1100")["id"]
        sales = ledger.account_by_number(ctx, "4100")["id"]
        result = ledger.post(ctx, date(2026, 3, 5), "journal", new_id(), [
            ledger.Line(bank, debit=Decimal("10.00")),
            ledger.Line(sales, credit=Decimal("10.00")),
        ])
        assert ledger.verify_chain(conn, cid) is None
        assert ledger.trial_balance_difference(ctx) == 0
        return result.seq


@pytest.mark.parametrize("name", PLUGIN_NAMES)
def test_plugin_installs_switches_and_posts(tmp_path, name):
    """Install, books check, switch off, switch on, post one row. Per plugin."""
    plugin = REGISTRY.plugins[name]
    engine, cid = fresh_books(tmp_path)
    try:
        for dependency in closure(name):
            install_plugin(engine, dependency)
        check_installed(engine)  # the books open with this plugin installed
        with engine.begin() as conn:
            check_books(conn)
            assert name in enabled_plugins(conn)
        with engine.connect() as conn:
            present = set(inspect(conn).get_table_names())
        assert set(plugin.manifest.owned_tables) <= present

        with engine.begin() as conn:
            disable_plugin(conn, name)
        with engine.connect() as conn:
            assert name not in enabled_plugins(conn)
        check_installed(engine)  # switched-off books still open

        with engine.begin() as conn:
            enable_plugin(conn, name)
        with engine.connect() as conn:
            assert name in enabled_plugins(conn)

        assert post_one_journal(engine, cid) == 1
    finally:
        engine.dispose()


def test_plugin_partial_indexes_stay_partial(tmp_path):
    """Live partial indexes clash on live rows only. Payments, purchases, stock."""
    engine, cid = fresh_books(tmp_path)
    try:
        for name in REGISTRY.order:
            if name in {"stock", "chart", "sales_quotes", "sales", "payments", "purchases"}:
                install_plugin(engine, name)
        with engine.begin() as conn:
            ctx = company_ctx(conn)
            inventory_account = ledger.account_by_number(ctx, "1300")["id"]
            supplier_id = new_id()
            customer_id = new_id()
            conn.execute(m.party.insert().values(id=supplier_id, company_id=cid, kind="supplier", name="Supp"))
            conn.execute(m.party.insert().values(id=customer_id, company_id=cid, kind="customer", name="Cust"))

        warehouse = m.metadata.tables["stock_warehouse"]

        def warehouse_row(is_default, position):
            with engine.begin() as conn:
                conn.execute(warehouse.insert().values(
                    id=new_id(), company_id=cid, name=f"W{position}", account_id=inventory_account,
                    is_default=is_default, position=position, created_at=now()))

        warehouse_row(True, 1)
        with pytest.raises(IntegrityError):
            warehouse_row(True, 2)  # a second default warehouse for this company
        warehouse_row(False, 3)
        warehouse_row(False, 4)

        link = m.metadata.tables["pay_link"]

        def link_row(state, key):
            with engine.begin() as conn:
                conn.execute(link.insert().values(
                    id=new_id(), company_id=cid, provider="stripe", invoice_number="INV-1",
                    customer_id=customer_id, currency="USD", amount="10.00", idempotency_key=key,
                    state=state, created_at=now(), changed_at=now()))

        link_row("unknown", "k1")
        with pytest.raises(IntegrityError):
            link_row("made", "k2")  # a second live link for the same invoice
        link_row("paid", "k3")
        link_row("paid", "k4")

        bill = m.metadata.tables["purchase_bill"]

        def bill_row(number, corrects_bill_id=None):
            with engine.begin() as conn:
                conn.execute(bill.insert().values(
                    id=new_id(), company_id=cid, number=number, supplier_id=supplier_id,
                    bill_date=date(2026, 1, 1), due_date=date(2026, 1, 31), currency="USD",
                    total=Decimal("10.00"), status="draft", created_at=now(),
                    functional_currency="USD", functional_total=Decimal("10.00"),
                    corrects_bill_id=corrects_bill_id))

        bill_row("B-1")
        bill_row("B-2")
        with engine.connect() as conn:
            first_bill_id = conn.execute(
                select(bill.c.id).where(bill.c.number == "B-1")).scalar_one()
        bill_row("B-3", corrects_bill_id=first_bill_id)
        with pytest.raises(IntegrityError):
            bill_row("B-4", corrects_bill_id=first_bill_id)  # two bills correcting one bill
    finally:
        engine.dispose()
