"""The feedback scan reads the columns that apps declare as holding names of people or businesses."""
from __future__ import annotations

import json
from datetime import date

import pytest
from sqlalchemy import inspect, select
from sqlalchemy.engine import make_url

from erpclaw_core import books_update, door, feedback, files, models as m, plugins
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_core.db import metadata
from erpclaw_core.plugins import BooksRefused, PluginRefused, REGISTRY, check_installed
from test_plugins import manifest as make_manifest

CONTACT, LEAD, LEAD_COMPANY = "Nadia Okafor", "Tomas Brandt", "Juniper Orthodontics"
SAID = f"{CONTACT} and {LEAD} from {LEAD_COMPANY} could not be found."
MASKED = "[name] and [name] from [name] could not be found."


def _post(engine, action: str, fields: dict) -> None:
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted


def _crm_records(engine) -> None:
    _post(engine, "add_lead", {"name": LEAD, "company": LEAD_COMPANY})
    _post(engine, "add_contact", {"name": CONTACT})


def _file_text(engine) -> str:
    with engine.connect() as conn:
        row = conn.execute(select(m.file_object).where(m.file_object.c.voucher_type == "feedback")
                           .order_by(m.file_object.c.created_at.desc(), m.file_object.c.id.desc())).mappings().first()
        return files.get(company_ctx(conn), row["id"]).decode("utf-8")


def _give_and_check(engine) -> None:
    """The card's "In the file" line and the file's bytes hold none of the three names."""
    owner = door.person(engine)
    card = door.act(engine, "give_feedback", {"answer": SAID}, owner)
    assert card["kind"] == "card", card
    assert {r["label"]: r["value"] for r in card["rows"]}["In the file"] == MASKED
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    text = _file_text(engine)
    assert json.loads(text)["answers"][-1]["answer"] == MASKED
    for name in (CONTACT, LEAD, LEAD_COMPANY):
        assert name not in text


def test_the_names_of_contacts_and_leads_are_masked_also_with_crm_off(engine):
    _crm_records(engine)
    _post(engine, "consent_feedback", {})
    _give_and_check(engine)
    _post(engine, "switch_off_plugin", {"plugin": "crm"})
    with engine.connect() as conn:
        assert not plugins.is_enabled(conn, "crm")
    _give_and_check(engine)


def test_another_companys_declared_names_are_not_read(engine):
    lead = metadata.tables["crm_lead"]
    with engine.begin() as conn:
        ctx = company_ctx(conn)  # read while the books hold one company
        conn.execute(m.company.insert().values(id="other", name="Other books", functional_currency="USD",
                                               fiscal_year_start_month=1, created_at=now()))
        conn.execute(lead.insert().values(
            id=new_id(), company_id="other", number="LD-OTHER-1", created_at=now(), name=LEAD,
            name_key=LEAD.lower(), company=LEAD_COMPANY, status="open", created_on=date(2026, 10, 26)))
        assert feedback.scan(ctx, SAID)[0] == SAID


def test_an_app_without_tables_is_passed_over_and_read_once_installed(engine):
    """These books hold every declaring app but email: the scan passes its column over until its table is there."""
    declared = {table for table, _ in plugins.name_columns()}
    assert declared == {"crm_contact", "crm_lead", "supplier_bank", "purchase_order", "quality_resolution",
                        "bank_account_detail", "pay_map", "pay_run", "email_sender"}
    said = "Mail from Stark Accounts Desk bounced."
    with engine.connect() as conn:
        assert declared - set(inspect(conn).get_table_names()) == {"email_sender"}
        assert feedback.scan(company_ctx(conn), said)[0] == said
    _post(engine, "switch_off_plugin", {"plugin": "email_folder"})  # one mail sender at a time
    plugins.install_plugin(engine, "email")
    with engine.begin() as conn:
        company_id = company_ctx(conn).company_id
        conn.execute(metadata.tables["email_sender"].insert().values(
            id=company_id, company_id=company_id, from_address="desk@stark.example",
            display_name="Stark Accounts Desk", smtp_host="mail.stark.example", port=587, security="starttls",
            username="desk", reply_to=None))
    with engine.connect() as conn:
        assert declared <= set(inspect(conn).get_table_names())
        assert feedback.scan(company_ctx(conn), said)[0] == "Mail from [name] bounced."


def test_the_name_of_a_suppliers_account_holder_is_masked(engine):
    _post(engine, "add_supplier", {"name": "Lakeside Paper Supply"})
    _post(engine, "set_supplier_bank", {"supplier": "Lakeside Paper Supply", "label": "main", "account_name": "Harriet Vale",
                                        "iban": "GB82WEST12345698765432"})
    with engine.connect() as conn:
        assert feedback.scan(company_ctx(conn), "Paid Harriet Vale twice.")[0] == "Paid [name] twice."


def test_books_from_before_the_declaration_mask_the_names_after_an_update(engine, runtime_login):
    _crm_records(engine)
    _post(engine, "consent_feedback", {})
    declaring = [name for name in REGISTRY.order if REGISTRY.plugins[name].manifest.name_columns]
    with engine.begin() as conn:
        for name in declaring:  # the record an engine without the declaration wrote
            before = REGISTRY.plugins[name].manifest.model_copy(update={"name_columns": []}).digest()
            conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == name).values(
                manifest_digest=before))
    with pytest.raises(BooksRefused):
        check_installed(engine)
    assert books_update.update(engine, make_url(runtime_login).username)["updated"] is True
    check_installed(engine)
    _give_and_check(engine)


def test_an_empty_declaration_keeps_the_manifest_digest():
    assert make_manifest(name_columns=[]).digest() == make_manifest().digest()
    assert make_manifest(name_columns=["sample.name"]).digest() != make_manifest().digest()


@pytest.mark.parametrize("columns, words", [
    (["party.name"], "is not a text column of its own company tables"),  # core's table
    (["crm_lead.nickname"], "is not a text column of its own company tables"),
    (["crm_lead.created_on"], "is not a text column of its own company tables"),
    (["crm_lead.name", "crm_lead.name"], "declares name column crm_lead.name twice"),
])
def test_the_loader_refuses_a_name_column_it_cannot_read(columns, words):
    plugins.load_plugins()
    crm = REGISTRY.plugins["crm"]
    planted = plugins.Plugin(manifest=crm.manifest.model_copy(update={"name_columns": columns}), kind=crm.kind,
                             contracts=crm.contracts)
    with pytest.raises(PluginRefused, match=words):
        plugins._check_name_columns(planted)
