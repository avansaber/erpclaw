"""Books upgrade through expenses_0002: tags on the expense, in the core tag store.

expenses_0002 adds a nullable `dimension_set_id` to the expense and leaves
every old row valid with no tags.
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


def _scripts():
    load_plugins()
    return branch_scripts(REGISTRY.plugins["expenses"].migrations)


def _migration():
    import erpclaw_expenses

    path = Path(erpclaw_expenses.__file__).parent / "migrations/versions/expenses_0002_expense_tags.py"
    spec = importlib.util.spec_from_file_location("expenses_0002_module", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_expenses_0002_follows_expenses_0001_as_the_single_head():
    scripts = _scripts()
    assert [s.revision for s in scripts if s.is_head] == ["expenses_0002"]
    rev = next(s for s in scripts if s.revision == "expenses_0002")
    assert rev.down_revision == "expenses_0001"


def test_expenses_0002_installs_the_tag_column_on_empty_books(engine):
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn)
        upgrade(conn, "expenses_0001")
        assert "dimension_set_id" not in {c["name"] for c in inspect(conn).get_columns("purchase_expense")}
        upgrade(conn, "expenses@head")
        assert "expenses_0002" in applied_revisions(conn)
    with engine.connect() as conn:
        columns = {c["name"]: c for c in inspect(conn).get_columns("purchase_expense")}
        assert columns["dimension_set_id"]["nullable"]
        fks = {(fk["name"], tuple(fk["constrained_columns"])) for fk in
               inspect(conn).get_foreign_keys("purchase_expense")}
        assert ("fk_purchase_expense_dimension_set", ("company_id", "dimension_set_id")) in fks


def _expense(conn, company, account, paid_from, number, tag=None):
    values = {"id": new_id(), "company_id": company, "number": number, "spent_on": date(2026, 3, 10),
              "account_id": account, "amount": "25.00", "paid_from_id": paid_from, "currency": "USD",
              "created_at": datetime(2026, 3, 10, 9, 0, tzinfo=timezone.utc), "dimension_set_id": tag}
    columns = ", ".join(k for k in values if k != "dimension_set_id" or tag is not None)
    params = {k: v for k, v in values.items() if k != "dimension_set_id" or tag is not None}
    conn.execute(text(f"INSERT INTO purchase_expense ({columns}) VALUES ({', '.join(':' + k for k in params)})"),
                 params)
    return values["id"]


def _accounts(conn, company):
    account = conn.execute(text("SELECT id FROM account WHERE company_id = :c AND is_group = false "
                                "AND root_type = 'expense' LIMIT 1"), {"c": company}).scalar_one()
    paid_from = conn.execute(text("SELECT id FROM account WHERE company_id = :c AND is_group = false "
                                  "AND root_type = 'asset' LIMIT 1"), {"c": company}).scalar_one()
    return account, paid_from


def test_an_existing_expense_upgrades_with_no_tags(engine):
    upgradeable_books(engine, core_head(), "sales_0014", br.chains()[1]["stock"][0])
    with engine.begin() as conn:
        upgrade(conn, "expenses_0001")
        company = conn.execute(text("SELECT id FROM company LIMIT 1")).scalar_one()
        account, paid_from = _accounts(conn, company)
        _expense(conn, company, account, paid_from, "EXP-T1")
    before = snapshot(engine)
    assert len(before["purchase_expense"]) == 1
    with engine.begin() as conn:
        upgrade(conn, "expenses@head")
    after = snapshot(engine)
    for name, rows in before.items():
        if name in ("alembic_version", "plugin_install"):
            continue
        assert len(after[name]) == len(rows), name
        # Every original column, including every amount, kept byte for byte.
        assert [{k: row[k] for k in old} for old, row in zip(rows, after[name])] == rows, name
    assert after["purchase_expense"][0]["dimension_set_id"] is None


def test_an_expense_may_carry_tags_from_the_core_tag_store(engine):
    with engine.begin() as conn:
        company = conn.execute(text("SELECT id FROM company LIMIT 1")).scalar_one()
        account, paid_from = _accounts(conn, company)
        tag = new_id()
        conn.execute(text("INSERT INTO dimension_set (id, company_id, content, digest, created_at) "
                           "VALUES (:id, :c, :content, :digest, :at)"),
                     {"id": tag, "c": company, "content": '{"Project": "Harbor"}',
                      "digest": "ef" * 32, "at": datetime(2026, 3, 10, 9, 0, tzinfo=timezone.utc)})
        expense = _expense(conn, company, account, paid_from, "EXP-T2", tag=tag)
        assert conn.execute(text("SELECT dimension_set_id FROM purchase_expense WHERE id = :i"),
                            {"i": expense}).scalar_one() == tag
        with pytest.raises(DBAPIError, match="fk_purchase_expense_dimension_set"):
            with conn.begin_nested():
                _expense(conn, company, account, paid_from, "EXP-T3", tag=new_id())


def test_expenses_0002_downgrade_is_refused():
    with pytest.raises(NotImplementedError):
        _migration().downgrade()
