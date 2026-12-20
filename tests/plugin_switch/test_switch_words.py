"""The wording the owner sees when managing apps."""
import asyncio
from dataclasses import replace
from decimal import Decimal

import pytest
from mcp import Client
from sqlalchemy import select

from conftest import drop_everything
from erpclaw_bank_feeds import tables as feed
from erpclaw_core import administration, door, models
from erpclaw_core.catalogue import catalogue, decide
from erpclaw_core.common import Refusal, company_ctx, new_id, now
from erpclaw_core.plugin_switch import LIST_PLUGINS, SWITCH_OFF_PLUGIN, SWITCH_ON_PLUGIN
from erpclaw_core.plugins import REGISTRY, disable_plugin
from test_plugin_switch_description import _new_books
from tests.books_server.test_books_server_helpers import build_open


@pytest.fixture
def books():
    eng = _new_books()
    try:
        yield eng, door.person(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.mark.postgres_only("more than one person in one books file")
def test_switch_on_card_says_app(books):
    """Check 5."""
    eng, owner = books
    missing = door.act(eng, "switch_on_plugin", {}, owner)
    assert (missing["code"], missing["field"], missing["text"]) == ("invalid_field", "plugin", "App: Field required")
    for value, field in ((1.5, "plugin"), ([1.5], "plugin.0")):
        numeric = door.act(eng, "switch_on_plugin", {"plugin": value}, owner)
        assert (numeric["code"], numeric["field"]) == ("not_exact", field)
        assert numeric["text"] == "Send the app name as text."
    with eng.begin() as conn:
        company_id = company_ctx(conn).company_id
        administration.add_person(conn, "App Manager", "manager", company_id)
        administration.grant(conn, "App Manager", ("install_plugins",), company_id)
    manager = door.person(eng, "App Manager")
    fields = {"plugin": "manufacturing"}
    card = door.act(eng, "switch_on_plugin", fields, manager)
    assert card["kind"] == "card", card
    assert card["title"] == "Switch on the Manufacturing app"
    assert {"label": "Adds", "value": "Recipes for what each product is made of.", "amounts": []} in card["rows"]
    result = door.approve(eng, card["card_id"], card["digest"], manager)
    assert result["kind"] == "posted", result
    assert result["text"] == "The Manufacturing app is on."
    assert result["data"] == {"plugin": "manufacturing", "status": "on"}

    off = door.act(eng, "switch_off_plugin", fields, manager)
    assert off["title"] == "Switch off the Manufacturing app"
    assert door.approve(eng, off["card_id"], off["digest"], manager)["kind"] == "posted"
    with eng.connect() as conn:
        entry = next(e for e in catalogue(conn) if e.plugin == "manufacturing" and e.state == "available")
    assert decide([entry], entry.id).text == "That needs the manufacturing app, which is switched off in these books."

    again = door.act(eng, "switch_on_plugin", fields, manager)
    assert any("The same switch on app was posted" in warning for warning in again["warnings"]), again


def test_unknown_app_refusal_says_app(books):
    """Check 6."""
    eng, owner = books
    refusal = door.act(eng, "switch_on_plugin", {"plugin": "payroll"}, owner)
    assert refusal["kind"] == "refusal", refusal
    assert refusal["code"] == "plugin_unknown"
    assert refusal["text"] == "ERPClaw has no app called payroll."
    assert refusal["field"] == "plugin"

    listed = door.act(eng, "list_plugins", {}, owner)
    assert refusal["choices"] == [
        {"label": row["title"], "fields": {"plugin": row["name"]}}
        for row in listed["data"]["rows"] if row["status"] == "off"
    ]
    assert {"label": "Manufacturing", "fields": {"plugin": "manufacturing"}} in refusal["choices"]

    with eng.begin() as conn:
        conn.execute(models.plugin_install.delete().where(models.plugin_install.c.name == "email"))
    listed = door.act(eng, "list_plugins", {}, owner)
    title = REGISTRY.plugins["email"].title
    assert f"Not set up in these books: {title}." in listed["text"]
    assert not any(row["name"] == "email" for row in listed["data"]["rows"])
    unavailable = door.act(eng, "switch_on_plugin", {"plugin": title}, owner)
    assert unavailable["code"] == "plugin_unknown" and unavailable["field"] == "plugin"
    assert unavailable["text"] == f"The {title} app ships with ERPClaw and is not set up in these books."
    assert not any(choice["fields"] == {"plugin": "email"} for choice in unavailable["choices"])
    with eng.connect() as conn:
        entry = next(e for e in catalogue(conn) if e.plugin == "email" and e.state == "available")
    assert decide([entry], entry.id).text == "That needs the email app, which ships with ERPClaw and is not set up in these books."

    with eng.begin() as conn:
        conn.execute(models.plugin_install.delete().where(models.plugin_install.c.name == "purchases"))
    for action, fields, app in (
        ("update_email_sender", {}, "email"),
        ("get_report", {"report": "open_purchase_orders"}, "purchases"),
    ):
        offer = door.act(eng, action, fields, owner)
        title = REGISTRY.plugins[app].title
        assert offer == {
            "kind": "switch_on", "action": action, "plugin": app, "title": title,
            "text": f"{title} is not switched on in these books. A card can switch it on.",
            "next_action": "switch_on_plugin", "next_fields": {"plugin": app},
        }


def test_catalogue_without_install_records(books):
    eng, _ = books
    with eng.connect() as conn:
        conn.exec_driver_sql("ALTER TABLE plugin_install RENAME TO former_install_records")
        entries = {entry.id: entry for entry in catalogue(conn)}
    assert entries["op.list_plugins"].state == "installed"
    entry = entries["op.update_email_sender"]
    assert (entry.state, entry.target) == ("available", "update_email_sender")
    assert decide([entry], entry.id).text == "That needs the email app, which ships with ERPClaw and is not set up in these books."


def test_tool_descriptions_say_app(books):
    """Check 7."""
    eng, owner = books
    offered = {tool["function"]["name"]: tool["function"] for tool in door.tools(eng, owner)}
    with eng.connect() as conn:
        entries = {entry.id: entry for entry in catalogue(conn)}

    async def list_titles():
        server = build_open(eng, owner).mcp_server
        async with Client(server, mode="legacy") as client:
            listed = await client.list_tools()
        return {tool.name: tool.title for tool in listed.tools}

    titles = asyncio.run(list_titles())
    for contract, start, plain, planned_name, field_help, label in (
        (LIST_PLUGINS, "List the apps", "list apps", "the app list", None, "list apps"),
        (SWITCH_ON_PLUGIN, "Switch on an app", "switch on apps", "switching on an app",
         "The app to switch on, as list_plugins names it.", "switch on app"),
        (SWITCH_OFF_PLUGIN, "Switch off an app", "switch off apps", "switching off an app",
         "The app to switch off, as list_plugins names it.", "switch off app"),
    ):
        name = contract.name
        schema = offered[name]
        assert schema["description"].startswith(start)
        assert contract.plain == plain
        assert contract.planned_name == planned_name
        entry = entries[f"op.{name}"]
        assert (entry.name, entry.target, entry.state) == (label, name, "installed")
        assert titles[name] == label.capitalize()
        if field_help is not None:
            declared = contract.tool_schema()["function"]["parameters"]["properties"]["plugin"]
            assert declared["description"] == field_help
            exposed = schema["parameters"]["properties"]["plugin"]["description"]
            if name == "switch_on_plugin":
                assert "manufacturing: Manufacturing. Recipes for what each product is made of." in exposed
            else:
                assert exposed == field_help

    choices = [entries[f"op.{name}"] for name in ("list_plugins", "switch_on_plugin", "switch_off_plugin")]
    assert decide(choices, "unsure").choices == ("list apps", "switch on app", "switch off app")
    assert SWITCH_ON_PLUGIN.no_date_reason == {"en": "switching on an app posts nothing."}
    assert SWITCH_OFF_PLUGIN.no_date_reason == {"en": "switching off an app posts nothing."}


def test_switch_off_card_shows_unavailable_open_work(books, monkeypatch):
    eng, owner = books
    app = {"plugin": "bank_feeds"}
    on = door.act(eng, "switch_on_plugin", app, owner)
    assert on["kind"] == "card", on
    assert door.approve(eng, on["card_id"], on["digest"], owner)["kind"] == "posted"
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        bank = conn.execute(select(models.account.c.id).where(
            models.account.c.company_id == ctx.company_id, models.account.c.number == "1100")).scalar_one()
        connection = new_id()
        conn.execute(feed.connection.insert().values(id=connection, company_id=ctx.company_id, label="Harbor feed"))
        conn.execute(feed.account_map.insert().values(
            id=new_id(), company_id=ctx.company_id, connection_id=connection, provider_account_id="checking",
            name="Checking", currency=ctx.currency, bank_account_id=bank))
        conn.execute(feed.staged_line.insert().values(
            id=new_id(), company_id=ctx.company_id, connection_id=connection, provider_account_id="checking",
            provider_line_id="pending-1", line_date=ctx.today, currency=ctx.currency, amount=Decimal("10.00"),
            description="Opening transfer", fetched_at=now()))
        for name in ("sales_documents", "payments", "warehouse"):
            if conn.execute(models.plugin_install.select().where(
                    models.plugin_install.c.name == name, models.plugin_install.c.status == "installed")).first():
                disable_plugin(conn, name)
    bank_card = door.act(eng, "switch_off_plugin", app, owner)
    assert bank_card["kind"] == "card", bank_card
    assert {"label": "Open work", "value": "1 bank line to import.", "amounts": []} in bank_card["rows"]
    assert "names tools where the app declares them" in SWITCH_OFF_PLUGIN.description

    def unavailable(ctx, inp):
        raise Refusal("The open work could not be read.", "work_unavailable")

    for name in ("sales.draft_invoices", "sales.due_work"):
        monkeypatch.setitem(REGISTRY.services, name, replace(REGISTRY.services[name], fn=unavailable))
    card = door.act(eng, "switch_off_plugin", {"plugin": "sales"}, owner)
    assert card["kind"] == "card", card
    assert {"label": "Open work", "value": "draft invoices (count unavailable); due work (count unavailable)",
            "amounts": []} in card["rows"]
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"


@pytest.mark.parametrize("app", ["projects", "pos"])
def test_cards_say_app_once_for_a_title_that_ends_in_it(books, app):
    eng, owner = books
    title = REGISTRY.plugins[app].title
    assert title.endswith(" app")

    on = door.act(eng, "switch_on_plugin", {"plugin": app}, owner)
    assert on["kind"] == "card", on
    assert on["title"] == f"Switch on the {title}"
    result = door.approve(eng, on["card_id"], on["digest"], owner)
    assert result["text"] == f"The {title} is on."

    off = door.act(eng, "switch_off_plugin", {"plugin": app}, owner)
    assert off["title"] == f"Switch off the {title}"
    result = door.approve(eng, off["card_id"], off["digest"], owner)
    assert result["text"] == f"The {title} is off."
