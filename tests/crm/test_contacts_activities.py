"""Contacts, activities and app admission through the books door."""

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import event, inspect
from sqlalchemy.exc import OperationalError

from erpclaw_core import door, models
from erpclaw_core.catalogue import catalogue
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_core.plugins import REGISTRY
from erpclaw_crm.migrations.versions import crm_0001_records
from erpclaw_crm.tables import contact as contact_table

from test_lead_conversion import TODAY, books, books_off


def test_a_contact_and_its_activity(books):
    """Contacts 1. Follow a contact from its lead to an open and then completed call."""
    lead = books.save("add_lead", name="Priya Shah")["number"]
    contact = books.save("add_contact", name="Priya Shah", lead=lead, phone="123")["number"]
    assert contact.startswith("CTC-")
    saved = books.read("get_contact", contact=contact)
    assert (saved["lead"], saved["phone"]) == (lead, "123")
    assert books.read("list_contacts", lead=lead, name="Shah")["rows"][0]["number"] == contact
    tomorrow = "2026-11-18"
    activity = books.save("record_activity", subject="Discuss renewal", kind="call", contact=contact,
                          due_date=tomorrow)["number"]
    listed, = books.read("list_activities", contact=contact, status="open", due_on_or_before=tomorrow)["rows"]
    assert (listed["number"], listed["due_date"]) == (activity, tomorrow)
    books.save("complete_activity", activity=activity)
    done, = books.read("list_activities", contact=contact, status="done")["rows"]
    assert (done["number"], done["done_on"]) == (activity, TODAY.isoformat())
    books.refuse("complete_activity", "crm_activity_done", "That activity is already done.", activity=activity)
    books.refuse("record_activity", "crm_bad_link", "Name exactly one of a lead, an opportunity or a contact.",
                 subject="Call", kind="call", lead=lead, contact=contact)
    books.refuse("complete_activity", "crm_unknown_activity", "There is no such activity.", activity="ACT-2026-99999")
    missing = books.refuse("record_activity", "crm_unknown_contact", "There is no contact Other Person.",
                           subject="Call", kind="call", contact="Other Person")
    assert not missing.get("choices")
    second = books.save("add_contact", name="Priya Shah")["number"]
    ambiguous = books.refuse("record_activity", "crm_contact_ambiguous",
                             subject="Call", kind="call", contact="priya shah")
    assert {choice["label"] for choice in ambiguous["choices"]} == {contact, second}


def test_the_planned_entry_stands_with_the_app_off(books_off):
    """Contacts 2. The off list and planned entry give way to CRM tools on switch-on."""
    books = books_off

    def planned_keys():
        with books.engine.connect() as conn:
            return {entry.id for entry in catalogue(conn)}

    def tool_names():
        return {tool["function"]["name"] for tool in door.tools(books.engine, books.owner)}

    assert "planned.crm" in planned_keys()
    assert "add_lead" not in tool_names()
    apps = books.read("list_plugins")["rows"]
    assert any(app["title"] == "CRM" and app["status"] == "off" for app in apps), apps
    card = books.card("switch_on_plugin", plugin="crm")
    disclosures = {row["label"]: row["value"] for row in card["rows"]}
    assert disclosures["Adds"] == "Leads, contacts, opportunities and activities."
    assert disclosures["Connects to"] == "Nothing outside this computer."
    assert disclosures["What is sent"] == "Nothing."
    assert books.approve(card)["kind"] == "posted"
    assert "planned.crm" not in planned_keys()
    assert "add_lead" in tool_names()
    books.save("switch_off_plugin", plugin="crm")
    assert "planned.crm" in planned_keys()
    assert "add_lead" not in tool_names()


def test_no_posting_and_no_second_customer_writer(books):
    """Contacts 3. Every CRM write leaves the ledger and stock moves alone."""
    from erpclaw_stock.tables import entry as stock_entry
    from tests.crm.scenarios import NO_MONEY_SCENARIOS

    tables = (models.posting, stock_entry, models.party)
    before = tuple(books.count(table) for table in tables)
    for action, scenario in NO_MONEY_SCENARIOS.items():
        fields, _ = scenario(None, books.engine)
        books.save(action, **fields)
    manifest = REGISTRY.plugins["crm"].manifest
    assert manifest.voucher_types == manifest.approval_amounts == []
    assert manifest.posting_types == {}
    assert tuple(books.count(table) for table in tables) == (*before[:2], before[2] + 1)


@pytest.mark.postgres_only("migration history")
def test_downgrade_protects_contacts(books):
    """The migration cannot drop a contact inserted after the emptiness check."""
    with books.engine.connect() as conn:
        company_id = company_ctx(conn).company_id

        def insert_contact_after_check(conn, cursor, statement, parameters, context, executemany):
            if statement != "SELECT 1 FROM crm_contact LIMIT 1":
                return
            with pytest.raises(OperationalError) as exc, books.engine.begin() as writer:
                writer.exec_driver_sql("SET LOCAL lock_timeout = '100ms'")
                writer.execute(contact_table.insert().values(
                    id=new_id(), company_id=company_id, number="CTC-2026-99999", created_at=now(),
                    name="Incoming contact", name_key="incoming contact"))
            assert exc.value.orig.sqlstate == "55P03"

        event.listen(conn, "after_cursor_execute", insert_contact_after_check)
        with Operations.context(MigrationContext.configure(conn)):
            crm_0001_records.downgrade()
        assert not set(crm_0001_records.creates) & set(inspect(conn).get_table_names())

    saved = books.save("add_contact", name="Existing contact")
    with books.engine.connect() as conn, Operations.context(MigrationContext.configure(conn)):
        with pytest.raises(RuntimeError, match="this downgrade would lose them"):
            crm_0001_records.downgrade()
        assert set(crm_0001_records.creates) <= set(inspect(conn).get_table_names())
    assert books.read("get_contact", contact=saved["number"])["name"] == "Existing contact"
