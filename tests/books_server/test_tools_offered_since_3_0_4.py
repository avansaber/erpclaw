"""Every tool that the books server offered an owner in release 3.0.4 is
offered today, in the tool list or in the loader's index.

``OFFERED_IN_3_0_4`` was read from release 3.0.4 (engine 98aea4545a14):
its books server, on the demo books, listing the tools for the owner with
the loader off. A tool that leaves on purpose goes into
``REMOVED_ON_PURPOSE`` with the day and the reason. Any other tool that
goes missing fails here, before it ships.

The check plays the books server as it ships: the release's own hold list
and the operations the release switches off, for the owner of the demo
books. It lists once with the loader off (the whole list) and once with
the loader on (the core in the list, every other offered tool in the
loader's index).

The export tools are offered by the person's rights: ``export_books`` to a
holder of ``export`` only, ``export_chart`` to anyone who may view. A
bookkeeper is not offered ``export_books``, and a call of it still gets
the door's ``forbidden``.
"""
from __future__ import annotations

import asyncio
import re

import pytest
from conftest import RELEASED, _set_planned
from mcp import Client
from sqlalchemy import select

from erpclaw_books_server import areas, held
from erpclaw_core import administration, door
from erpclaw_core import models as m
from test_books_server_helpers import build_open, meta, tool_payload

#: The tools the books server of release 3.0.4 offered the owner of the
#: demo books, with the loader off.
OFFERED_IN_3_0_4 = (
    "add_account", "add_bank_account", "add_cash_account", "add_customer",
    "add_dimension_kind", "add_dimension_value", "add_item", "add_person",
    "add_supplier", "add_tax_rate", "apply_invoice_discount", "attach_files",
    "cancel_bill", "cancel_invoice", "cancel_stock_movement", "change_customer",
    "change_estimate", "change_item", "change_recurring_invoice", "change_supplier",
    "change_tax_rate", "close_year", "convert_estimate", "create_credit_note",
    "create_estimate", "create_invoice", "create_recurring_invoice",
    "create_sales_order", "delete_draft_bill", "deliver_order", "email_estimate",
    "email_invoice", "end_recurring_invoice", "explain_difference", "export_books",
    "freeze_dimension_value", "get_approval_status", "get_customer_statement",
    "get_estimate", "get_estimate_document", "get_exchange_rate",
    "get_invoice_document", "get_metric", "get_report", "import_statement",
    "list_accounts", "list_attachments", "list_bills", "list_customers",
    "list_dimensions", "list_due_invoices", "list_due_reminders", "list_estimates",
    "list_invoices", "list_items", "list_plugins", "list_recurring_invoices",
    "list_statements", "list_suppliers", "list_tagged_lines", "list_tax_rates",
    "list_transactions", "lock_periods", "make_due_invoices", "open_fiscal_year",
    "pause_recurring_invoice", "pay_supplier", "recategorize_transaction",
    "reconcile_account", "record_bill", "record_expense", "record_goods_received",
    "record_journal", "record_opening_position", "record_opening_stock",
    "record_payment", "record_stock_count", "record_tax_payment",
    "record_tax_refund", "record_transfer", "refund_customer", "remove_attachment",
    "resume_recurring_invoice", "resume_reminders", "reverse_goods_received",
    "reverse_payment", "reverse_supplier_payment", "reverse_tax_payment",
    "run_year_end_checklist", "send_due_reminders", "send_payment_reminder",
    "set_billing_address", "set_company_profile", "set_customer_tax_exempt",
    "set_exchange_rate", "set_reminder_plan", "set_up_company",
    "skip_recurring_run", "stop_reminders", "submit_bill", "submit_invoice",
    "switch_on_plugin", "write_off_invoice", "write_off_stock",
)

#: The tools of release 3.0.4 that left on purpose: name -> (day, reason).
#: Keep it short; a name here must be a tool of 3.0.4 that is offered no more.
REMOVED_ON_PURPOSE: dict[str, tuple[str, str]] = {}

DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")

pytestmark = pytest.mark.usefixtures("full_index")


@pytest.fixture
def as_shipped(monkeypatch):
    """The books server as the release ships it: its own hold list, and the
    operations the release switches off are off again."""
    _set_planned(monkeypatch, RELEASED)
    held.listed.cache_clear()
    monkeypatch.setattr(held, "HELD_FILE", held.SHIPPED_FILE)
    yield
    held.listed.cache_clear()


def _index_names(description: str) -> set[str]:
    """The tool names of the loader's index lines, as a client reads them."""
    lines = description.split("\n")
    assert lines[0] == areas.INTRO
    names: set[str] = set()
    for line in lines[1:]:
        assert "): " in line or ": " in line, line
        tools = line.rsplit("): ", 1)[1] if "): " in line else line.split(": ", 1)[1]
        names.update(name.strip() for name in tools.split(",") if name.strip())
    return names


def _offered(engine, person, *, loader: bool) -> tuple[set[str], set[str]]:
    """(the tool list, the loader's index) for one person."""
    async def scenario():
        built = build_open(engine, person, loader=loader)
        async with Client(built.mcp_server, mode="legacy") as client:
            return (await client.list_tools()).tools

    listed = asyncio.run(scenario())
    names = {tool.name for tool in listed}
    loader_tool = [tool for tool in listed if tool.name == "load_tools"]
    if not loader:
        assert not loader_tool
        return names, set()
    assert len(loader_tool) == 1
    return names, _index_names(loader_tool[0].description)


def _kept() -> set[str]:
    return set(OFFERED_IN_3_0_4) - set(REMOVED_ON_PURPOSE)


def test_the_list_of_3_0_4_names_each_tool_once():
    assert len(OFFERED_IN_3_0_4) == len(set(OFFERED_IN_3_0_4)) == 104
    assert "export_books" in OFFERED_IN_3_0_4


def test_each_removed_tool_is_dated_and_was_a_tool_of_3_0_4():
    for name, (day, reason) in REMOVED_ON_PURPOSE.items():
        assert name in OFFERED_IN_3_0_4, name
        assert DAY.match(day), (name, day)
        assert reason.strip(), name


def test_every_3_0_4_tool_is_in_the_owners_list_with_the_loader_off(engine, as_shipped):
    names, _ = _offered(engine, door.person(engine), loader=False)
    assert sorted(_kept() - names) == []
    assert sorted(set(REMOVED_ON_PURPOSE) & names) == []


def test_every_3_0_4_tool_is_listed_or_indexed_for_the_owner_with_the_loader_on(
        engine, as_shipped):
    names, index = _offered(engine, door.person(engine), loader=True)
    assert "load_tools" in names
    assert sorted(_kept() - (names | index)) == []
    assert sorted(set(REMOVED_ON_PURPOSE) & (names | index)) == []


def test_the_export_tools_are_in_the_year_end_index_line_for_the_owner(engine, as_shipped):
    owner = door.person(engine)
    names, index = _offered(engine, owner, loader=True)
    assert {"export_books", "export_chart"} <= index
    assert not {"export_books", "export_chart"} & names
    year_end = areas.group(names | index)["year_end"]
    assert year_end[-2:] == ["export_books", "export_chart"]
    listed, _ = _offered(engine, owner, loader=False)
    assert {"export_books", "export_chart"} <= listed


@pytest.mark.postgres_only("roles and grants")
def test_a_bookkeeper_is_offered_export_chart_and_not_export_books(engine, as_shipped):
    """Offered by rights: the bookkeeper holds no ``export``, so the door
    leaves ``export_books`` out of that list and out of the index; a call
    of it gets the door's refusal."""
    with engine.begin() as conn:
        company_id = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_person(conn, "Bella", "bookkeeper", company_id)
    bella = door.person(engine, "Bella")
    for loader in (False, True):
        names, index = _offered(engine, bella, loader=loader)
        assert "export_books" not in names | index, loader
        assert "export_chart" in names | index, loader

    async def call():
        built = build_open(engine, bella)
        async with Client(built.mcp_server, mode="legacy") as client:
            return tool_payload(await client.call_tool(
                "export_books", {}, meta=meta("s-bella")))

    out = asyncio.run(call())
    assert out["kind"] == "refusal" and out["code"] == "forbidden", out
