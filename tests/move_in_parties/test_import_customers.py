"""Customers from a file: counts, names, contacts, old ids and the batch record."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import approvals, models as m, setup
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY, load_plugins

CUSTOMERS_CSV = (
    "Customer,Email,City,Old ID\n"
    "Acme Corporation,ap@acme.example,Austin,C-001\n"
    "Hooli,hello@hooli.example,,C-002\n"
    "Wayne Enterprises,,,C-003\n"
)

CUSTOMERS_MAP = {"Customer": "customer", "Email": "email", "City": "city", "Old ID": "old_id"}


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


def test_customers_file_imports_with_contacts_and_old_ids(books):
    _hold(books, "customers.csv", CUSTOMERS_CSV)
    contract = REGISTRY.contracts["import_movein_customers"]
    card = approvals.propose(books, contract, {"file": "customers.csv", "source": "spreadsheet",
                                               "column_map": CUSTOMERS_MAP})
    assert card.status == "card", (card.status, card.text)
    assert card.card is not None
    lines = {label: value for label, value in card.card["lines"]}
    assert lines["File"] == "customers.csv"
    assert lines["Kind"] == "customers"
    assert lines["Source"] == "spreadsheet"
    assert lines["Rows"] == "3 rows"
    assert lines["Row 2"] == "Acme Corporation, ap@acme.example, Austin, old id C-001"
    assert lines["Row 3"] == "Hooli, hello@hooli.example, old id C-002"
    assert lines["Row 4"] == "Wayne Enterprises, old id C-003"
    assert card.card["books"] == ["Nothing is posted."]
    assert card.card["amounts"] == []
    assert card.card.get("filled_in", []) == []
    out = approvals.approve(books, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert out.text == "Imported 3 customers from customers.csv as batch 1."
    assert out.data == {"batch": 1, "count": 3}
    with books.connect() as conn:
        ctx = company_ctx(conn)
        found = {r["name"]: r for r in
                 conn.execute(select(m.party).where(m.party.c.company_id == ctx.company_id,
                                                    m.party.c.kind == "customer")).mappings()}
        assert sorted(found) == ["Acme Corporation", "Hooli", "Wayne Enterprises"]
        assert found["Acme Corporation"]["email"] == "ap@acme.example"
        assert found["Acme Corporation"]["city"] == "Austin"
        assert found["Hooli"]["email"] == "hello@hooli.example"
        assert found["Hooli"]["city"] is None
        assert found["Wayne Enterprises"]["email"] is None
        refs = {(r["external_id"], r["local_id"]) for r in conn.execute(select(m.external_ref).where(
            m.external_ref.c.company_id == ctx.company_id,
            m.external_ref.c.external_system == "spreadsheet",
            m.external_ref.c.object_type == "customer")).mappings()}
        by_name = {r["id"]: r["name"] for r in found.values()}
        assert {(old, by_name[pid]) for old, pid in refs} == {
            ("C-001", "Acme Corporation"), ("C-002", "Hooli"), ("C-003", "Wayne Enterprises")}
    status = _run(books, "movein_status", {})
    assert status.data["signoff"] is None
    assert len(status.data["batches"]) == 1
    batch = status.data["batches"][0]
    assert batch["id"] == 1
    assert batch["kind"] == "customers"
    assert batch["file"] == "customers.csv"
    assert batch["source"] == "spreadsheet"
    assert batch["rows"] == 3
    assert batch["total"] is None
    assert batch["date"] == "2026-10-26"
    assert batch["state"] == "committed"
    assert batch["lines"] == [{"row": 2, "old_id": "C-001", "local": "Acme Corporation"},
                              {"row": 3, "old_id": "C-002", "local": "Hooli"},
                              {"row": 4, "old_id": "C-003", "local": "Wayne Enterprises"}]


def test_customers_file_with_payment_days(books):
    _hold(books, "days.csv", "Customer,Email,City,Old ID,Days\nAcme,a@x.example,Austin,C-1,30\n")
    contract = REGISTRY.contracts["import_movein_customers"]
    card = approvals.propose(books, contract, {
        "file": "days.csv", "source": "spreadsheet",
        "column_map": {"Customer": "customer", "Email": "email", "City": "city",
                       "Old ID": "old_id", "Days": "payment_days"}})
    assert card.status == "card", (card.status, card.text)
    lines = {label: value for label, value in card.card["lines"]}
    assert lines["Row 2"] == "Acme, a@x.example, Austin, 30 days, old id C-1"
    out = approvals.approve(books, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert out.data == {"batch": 1, "count": 1}
    with books.connect() as conn:
        ctx = company_ctx(conn)
        row = conn.execute(select(m.party).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer")).mappings().one()
        assert row["payment_days"] == 30
