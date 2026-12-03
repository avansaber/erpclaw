"""Suppliers from a file: with codes and contacts, and without codes."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import approvals, models as m, setup
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY, load_plugins

SUPPLIERS_CSV = (
    "Supplier,Email,City,Old ID\n"
    "Initech Supply,billing@initech.example,Denver,V-001\n"
    "Pied Piper Parts,,,V-002\n"
)

SUPPLIERS_MAP = {"Supplier": "supplier", "Email": "email", "City": "city", "Old ID": "old_id"}

FULL_CSV = (
    "Supplier,Email,City,Days,Code,Phone,Tax,Currency,Old ID\n"
    "Acme,billing@acme.example,Austin,30,SUP-0007,555-0100,DE-123,EUR,V-1\n"
)

FULL_MAP = {"Supplier": "supplier", "Email": "email", "City": "city", "Days": "payment_days",
            "Code": "code", "Phone": "phone", "Tax": "tax_number", "Currency": "currency",
            "Old ID": "old_id"}


@pytest.fixture
def books():
    load_plugins()
    eng = empty_books()
    try:
        setup.create_company(eng, "Acme Test Co")
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _hold(eng, name, text, person="owner"):
    from move_in_support import hold_as_csv, hold_csv

    data = text.encode("utf-8")
    first = data.decode("utf-8-sig").splitlines()[0] if data else ""
    if "," in first or "\t" in first:
        hold_csv(eng, person, name, data)
    else:
        hold_as_csv(eng, person, name, data)


def _run(eng, action, fields):
    contract = REGISTRY.contracts[action]
    with eng.connect() as conn:
        return contract.run(company_ctx(conn), contract.input_model.model_validate(fields))


def test_suppliers_file_imports_with_contacts_and_old_ids(books):
    _hold(books, "suppliers.csv", SUPPLIERS_CSV)
    contract = REGISTRY.contracts["import_movein_suppliers"]
    card = approvals.propose(books, contract, {"file": "suppliers.csv", "source": "spreadsheet",
                                               "column_map": SUPPLIERS_MAP})
    assert card.status == "card", (card.status, card.text)
    lines = {label: value for label, value in card.card["lines"]}
    assert lines["Kind"] == "suppliers"
    assert lines["Rows"] == "2 rows"
    assert lines["Row 2"] == "Initech Supply, billing@initech.example, Denver, old id V-001"
    assert lines["Row 3"] == "Pied Piper Parts, old id V-002"
    assert lines["Codes"] == "SUP-0001 to SUP-0002 (the next supplier codes)"
    assert card.card["books"] == ["Nothing is posted."]
    out = approvals.approve(books, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert out.text == "Imported 2 suppliers from suppliers.csv as batch 1."
    assert out.data == {"batch": 1, "count": 2}
    with books.connect() as conn:
        ctx = company_ctx(conn)
        found = {r["name"]: r for r in
                 conn.execute(select(m.party).where(m.party.c.company_id == ctx.company_id,
                                                    m.party.c.kind == "supplier")).mappings()}
        assert sorted(found) == ["Initech Supply", "Pied Piper Parts"]
        assert found["Initech Supply"]["code"] == "SUP-0001"
        assert found["Pied Piper Parts"]["code"] == "SUP-0002"
        refs = {(r["external_id"], r["local_id"]) for r in conn.execute(select(m.external_ref).where(
            m.external_ref.c.company_id == ctx.company_id,
            m.external_ref.c.external_system == "spreadsheet",
            m.external_ref.c.object_type == "supplier")).mappings()}
        by_name = {r["id"]: r["name"] for r in found.values()}
        assert {(old, by_name[pid]) for old, pid in refs} == {
            ("V-001", "Initech Supply"), ("V-002", "Pied Piper Parts")}
    status = _run(books, "movein_status", {})
    assert len(status.data["batches"]) == 1
    batch = status.data["batches"][0]
    assert batch["kind"] == "suppliers"
    assert batch["lines"] == [{"row": 2, "old_id": "V-001", "local": "Initech Supply"},
                              {"row": 3, "old_id": "V-002", "local": "Pied Piper Parts"}]


def test_suppliers_file_with_codes_and_contacts(books):
    _hold(books, "full-suppliers.csv", FULL_CSV)
    contract = REGISTRY.contracts["import_movein_suppliers"]
    card = approvals.propose(books, contract, {"file": "full-suppliers.csv", "source": "spreadsheet",
                                               "column_map": FULL_MAP})
    assert card.status == "card", (card.status, card.text)
    lines = {label: value for label, value in card.card["lines"]}
    assert lines["Row 2"] == ("Acme, billing@acme.example, Austin, code SUP-0007, phone 555-0100, "
                              "tax number DE-123, EUR, 30 days, old id V-1")
    assert "Codes" not in lines
    out = approvals.approve(books, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    with books.connect() as conn:
        ctx = company_ctx(conn)
        row = conn.execute(select(m.party).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "supplier")).mappings().one()
        assert row["code"] == "SUP-0007"
        assert row["phone"] == "555-0100"
        assert row["tax_number"] == "DE-123"
        assert row["currency"] == "EUR"
        assert row["payment_days"] == 30
