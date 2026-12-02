"""Books upgrade through purchases_0004: origin fields on the bill, tags on the line, and the supplier tables.

purchases_0004 adds nullable origin columns (and `opening`, false for every
row so far) to the bill, tags to the bill line, and the `supplier_bank` and
`supplier_profile` tables keyed by company and supplier. Every old row stays
valid: old bills are not opening documents, and the new tables start empty.
"""
from __future__ import annotations

import importlib.util
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError

from backup_support import snapshot, upgradeable_books
from conftest import drop_everything
from erpclaw_core import backup_reflect as br
from erpclaw_core.common import new_id
from erpclaw_core.migrate import applied_revisions, branch_scripts, core_head, upgrade
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_purchases import MANIFEST


def _scripts():
    load_plugins()
    return branch_scripts(REGISTRY.plugins["purchases"].migrations)


def _migration():
    import erpclaw_purchases

    path = Path(erpclaw_purchases.__file__).parent / "migrations/versions/purchases_0004_opening_and_supplier.py"
    spec = importlib.util.spec_from_file_location("purchases_0004_module", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_purchases_0004_follows_purchases_0003_as_the_single_head():
    scripts = _scripts()
    assert len([s for s in scripts if s.is_head]) == 1
    rev = next(s for s in scripts if s.revision == "purchases_0004")
    assert rev.down_revision == "purchases_0003"


def test_purchases_0004_installs_its_columns_and_tables_on_empty_books(engine):
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn)
        upgrade(conn, "purchases_0003")
        bill = {c["name"] for c in inspect(conn).get_columns("purchase_bill")}
        assert not {"original_date", "old_number", "opening", "made_by"} & bill
        assert "supplier_bank" not in inspect(conn).get_table_names()
        assert "supplier_profile" not in inspect(conn).get_table_names()
        upgrade(conn, "purchases_0004")
        assert "purchases_0004" in applied_revisions(conn)
    with engine.connect() as conn:
        bill = {c["name"]: c for c in inspect(conn).get_columns("purchase_bill")}
        assert bill["original_date"]["nullable"] and bill["old_number"]["nullable"]
        assert bill["opening"]["nullable"] is False and bill["opening"]["default"] is not None
        assert bill["made_by"]["nullable"]
        line = {c["name"]: c for c in inspect(conn).get_columns("purchase_bill_line")}
        assert line["dimension_set_id"]["nullable"]
        fks = {(fk["name"], tuple(fk["constrained_columns"])) for fk in
               inspect(conn).get_foreign_keys("purchase_bill_line")}
        assert ("fk_purchase_bill_line_dimension_set", ("company_id", "dimension_set_id")) in fks
        bank = {c["name"]: c for c in inspect(conn).get_columns("supplier_bank")}
        assert set(bank) == {"id", "company_id", "supplier_id", "label", "account_name", "number",
                             "iban", "bic"}
        assert bank["id"]["nullable"] is False and bank["company_id"]["nullable"] is False
        assert bank["supplier_id"]["nullable"] is False
        profile = {c["name"]: c for c in inspect(conn).get_columns("supplier_profile")}
        assert set(profile) == {"id", "company_id", "supplier_id", "type", "note"}
        uniques = {tuple(sorted(u["column_names"])) for u in inspect(conn).get_unique_constraints("supplier_bank")}
        assert tuple(sorted(("company_id", "id"))) in uniques
        assert tuple(sorted(("company_id", "supplier_id", "label"))) in uniques
        uniques = {tuple(sorted(u["column_names"])) for u in inspect(conn).get_unique_constraints("supplier_profile")}
        assert tuple(sorted(("company_id", "id"))) in uniques
        assert tuple(sorted(("company_id", "supplier_id"))) in uniques
    assert {"supplier_bank", "supplier_profile"} <= set(MANIFEST.owned_tables)


def _supplier(conn, company, name):
    supplier = new_id()
    conn.execute(text("INSERT INTO party (id, company_id, kind, name) VALUES (:id, :c, 'supplier', :n)"),
                 {"id": supplier, "c": company, "n": name})
    return supplier


def _draft_bill(conn, company, supplier, number, total="100.00", **overrides):
    values = {"id": new_id(), "company_id": company, "number": number, "supplier_id": supplier,
              "bill_date": date(2026, 3, 10), "due_date": date(2026, 4, 9), "currency": "USD",
              "total": total, "status": "draft", "created_at": datetime(2026, 3, 10, 9, 0, tzinfo=timezone.utc),
              "functional_currency": "USD", "functional_total": total}
    values.update(overrides)
    columns = ", ".join(values)
    conn.execute(text(f"INSERT INTO purchase_bill ({columns}) VALUES ({', '.join(':' + k for k in values)})"),
                 values)
    return values["id"]


def _bill_line(conn, company, bill, account, amount="100.00", tag=None):
    values = {"id": new_id(), "company_id": company, "bill_id": bill, "currency": "USD",
              "account_id": account, "amount": amount}
    if tag is not None:
        values["dimension_set_id"] = tag
    columns = ", ".join(values)
    conn.execute(text(f"INSERT INTO purchase_bill_line ({columns}) VALUES "
                      f"({', '.join(':' + k for k in values)})"), values)
    return values["id"]


def test_an_existing_bill_and_line_upgrade_with_the_origin_empty_and_not_opening(engine):
    upgradeable_books(engine, core_head(), "sales_0014", br.chains()[1]["stock"][0])
    with engine.begin() as conn:
        upgrade(conn, "purchases_0003")
        company = conn.execute(text("SELECT id FROM company LIMIT 1")).scalar_one()
        account = conn.execute(text("SELECT id FROM account WHERE company_id = :c AND is_group = false "
                                    "AND root_type = 'expense' LIMIT 1"), {"c": company}).scalar_one()
        supplier = _supplier(conn, company, "Acme Parts")
        bill = _draft_bill(conn, company, supplier, "BILL-T1")
        _bill_line(conn, company, bill, account)
    before = snapshot(engine)
    assert len(before["purchase_bill"]) == 1 and len(before["purchase_bill_line"]) == 1
    with engine.begin() as conn:
        upgrade(conn, "purchases@head")
    after = snapshot(engine)
    for name, rows in before.items():
        if name in ("alembic_version", "plugin_install"):
            continue
        assert len(after[name]) == len(rows), name
        # Every original column, including every amount, kept byte for byte.
        assert [{k: row[k] for k in old} for old, row in zip(rows, after[name])] == rows, name
    row = after["purchase_bill"][0]
    assert row["opening"] is False
    assert row["original_date"] is None and row["old_number"] is None and row["made_by"] is None
    assert after["purchase_bill_line"][0]["dimension_set_id"] is None
    assert after["supplier_bank"] == [] and after["supplier_profile"] == []


def test_a_new_bill_is_not_opening_unless_said_and_keeps_its_origin(engine):
    with engine.begin() as conn:
        company = conn.execute(text("SELECT id FROM company LIMIT 1")).scalar_one()
        supplier = _supplier(conn, company, "Wayne Parts")
        plain = _draft_bill(conn, company, supplier, "BILL-T2")
        row = conn.execute(text("SELECT opening, original_date, old_number, made_by FROM purchase_bill "
                                "WHERE id = :i"), {"i": plain}).mappings().one()
        assert row["opening"] is False
        assert row["original_date"] is None and row["old_number"] is None and row["made_by"] is None
        kept = _draft_bill(conn, company, supplier, "BILL-T3", opening=True, original_date=date(2025, 12, 20),
                           old_number="OLD-9", made_by="move-in")
        row = conn.execute(text("SELECT opening, original_date, old_number, made_by FROM purchase_bill "
                                "WHERE id = :i"), {"i": kept}).mappings().one()
        assert (row["opening"], str(row["original_date"]), row["old_number"], row["made_by"]) == (
            True, "2025-12-20", "OLD-9", "move-in")


def test_a_bill_whose_due_date_precedes_its_bill_date_is_accepted(engine):
    with engine.begin() as conn:
        company = conn.execute(text("SELECT id FROM company LIMIT 1")).scalar_one()
        supplier = _supplier(conn, company, "Hooli Parts")
        bill = _draft_bill(conn, company, supplier, "BILL-T4", bill_date=date(2026, 3, 10),
                           due_date=date(2026, 2, 1))
        row = conn.execute(text("SELECT bill_date, due_date FROM purchase_bill WHERE id = :i"),
                           {"i": bill}).mappings().one()
        assert (str(row["bill_date"]), str(row["due_date"])) == ("2026-03-10", "2026-02-01")


def test_supplier_bank_and_profile_rows_are_keyed_by_company_and_supplier(engine):
    with engine.begin() as conn:
        company = conn.execute(text("SELECT id FROM company LIMIT 1")).scalar_one()
        supplier = _supplier(conn, company, "Initech Parts")
        conn.execute(text("INSERT INTO supplier_bank (id, company_id, supplier_id, label, account_name, number, "
                           "iban, bic) VALUES (:id, :c, :s, 'Main', 'Initech Parts Ltd', '12345678', "
                           "'GB29NWBK60161331926819', 'NWBKGB2L')"),
                     {"id": new_id(), "c": company, "s": supplier})
        conn.execute(text("INSERT INTO supplier_profile (id, company_id, supplier_id, type, note) "
                           "VALUES (:id, :c, :s, 'goods', 'test')"),
                     {"id": new_id(), "c": company, "s": supplier})
        with pytest.raises(DBAPIError, match="uq_supplier_bank_label"):
            with conn.begin_nested():
                conn.execute(text("INSERT INTO supplier_bank (id, company_id, supplier_id, label) "
                                   "VALUES (:id, :c, :s, 'Main')"),
                             {"id": new_id(), "c": company, "s": supplier})
        with pytest.raises(DBAPIError, match="uq_supplier_profile_supplier"):
            with conn.begin_nested():
                conn.execute(text("INSERT INTO supplier_profile (id, company_id, supplier_id) "
                                   "VALUES (:id, :c, :s)"), {"id": new_id(), "c": company, "s": supplier})
        with pytest.raises(DBAPIError, match="fk_supplier_bank_supplier"):
            with conn.begin_nested():
                conn.execute(text("INSERT INTO supplier_bank (id, company_id, supplier_id) "
                                   "VALUES (:id, :c, :s)"),
                             {"id": new_id(), "c": company, "s": new_id()})


def test_a_bill_line_may_carry_tags_from_the_core_tag_store(engine):
    with engine.begin() as conn:
        company = conn.execute(text("SELECT id FROM company LIMIT 1")).scalar_one()
        account = conn.execute(text("SELECT id FROM account WHERE company_id = :c AND is_group = false "
                                    "AND root_type = 'expense' LIMIT 1"), {"c": company}).scalar_one()
        supplier = _supplier(conn, company, "Pied Piper Parts")
        bill = _draft_bill(conn, company, supplier, "BILL-T5")
        tag = new_id()
        conn.execute(text("INSERT INTO dimension_set (id, company_id, content, digest, created_at) "
                           "VALUES (:id, :c, :content, :digest, :at)"),
                     {"id": tag, "c": company, "content": '{"Project": "Harbor"}',
                      "digest": "cd" * 32, "at": datetime(2026, 3, 10, 9, 0, tzinfo=timezone.utc)})
        _bill_line(conn, company, bill, account, tag=tag)
        assert conn.execute(text("SELECT dimension_set_id FROM purchase_bill_line WHERE bill_id = :b"),
                            {"b": bill}).scalar_one() == tag
        with pytest.raises(DBAPIError, match="fk_purchase_bill_line_dimension_set"):
            with conn.begin_nested():
                _bill_line(conn, company, bill, account, tag=new_id())


def test_purchases_0004_downgrade_is_refused():
    with pytest.raises(NotImplementedError):
        _migration().downgrade()
