"""Books upgrade through the 3.x core-schema revision, downgrade back, and restore with upgrade.

The revision below is read from the migration file itself (`*_3x_core_schema.py`), never a literal: the merge
renames the file to the next free number, and the pre-change schema is its `down_revision`.
"""
from __future__ import annotations

import re

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from backup_support import assert_currency_rows_upgraded, open_target, pg_new, snapshot, upgradeable_books  # noqa: F401 (a fixture)
from erpclaw_core import backup_reflect as br, ledger, restore_upgrade as ru
from erpclaw_core import models as m
from erpclaw_core.migrate import CORE_VERSIONS, applied_revisions, config, core_head, upgrade
from erpclaw_core.plugins import REGISTRY, check_installed

from conftest import drop_everything

CHART_2A = (
    ("5220", "Purchase Price Variance", "expense", "5000", "purchase_price_variance", "debit"),
    ("5240", "Standard Cost Variance", "expense", "5000", "standard_cost_variance", "debit"),
    ("2180", "Credit Card Payable", "liability", "2000", "credit_card", "credit"),
    ("1910", "Temporary Opening", "asset", "1000", "opening_clearing", "debit"),
    ("1920", "Suspense", "asset", "1000", "suspense", "debit"),
)
ROLES = {
    "receivable": (None, None), "payable": (None, None), "bank": (None, None),
    "rounding": (None, None), "retained_earnings": (None, None), "income": (None, None),
    **{role: (root, side) for role, (root, side) in m.ROLE_SIDES.items()},
}


def app_roles() -> dict:
    """Every role an app declares, with the app that holds it and its root and side."""
    return {role.name: (plugin.name, role.root, role.side)
            for plugin in REGISTRY.plugins.values() if plugin.name != "core"
            for role in plugin.manifest.account_roles}


def _revisions() -> tuple[str, str]:
    """The core-schema revision and its parent, from the migration file's own headers."""
    [path] = sorted(CORE_VERSIONS.glob("*_3x_core_schema.py"))
    text = path.read_text()
    rev = re.search(r"^revision = '([0-9a-z_]+)'", text, re.M).group(1)
    down = re.search(r"^down_revision = '([0-9a-z_]+)'", text, re.M).group(1)
    return rev, down


def _downgrade(conn, rev: str, down: str) -> None:
    """Core's branch back to `down`: the plugin branches stay applied, so their version rows step aside
    for the core-only downgrade and return right after."""
    kept = [v for v in conn.execute(text("SELECT version_num FROM alembic_version")).scalars() if v != rev]
    conn.execute(text("DELETE FROM alembic_version WHERE version_num <> :rev"), {"rev": rev})
    command.downgrade(config(conn, locations=[CORE_VERSIONS]), down)
    for v in kept:
        conn.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": v})


def _guarddef(conn) -> str:
    return conn.execute(text("SELECT pg_get_functiondef('erpclaw_supplier_payable_update()' ::regprocedure)"),
                        ).scalar_one()


def _at_down(engine):
    """Demo history in the pre-change schema, at the heads of the sales and stock branches."""
    rev, down = _revisions()
    heads = br.chains()[1]
    upgradeable_books(engine, down, heads["sales"][0], heads["stock"][0])
    return rev, down


def test_the_core_schema_revision_follows_its_parent_in_one_core_chain():
    rev, down = _revisions()
    scripts = ScriptDirectory.from_config(config(plugins=False))
    assert scripts.get_heads() == [core_head()]
    assert scripts.get_revision(rev).down_revision == down
    assert rev in {script.revision for script in scripts.walk_revisions()}


def test_upgrade_on_empty_books_seeds_roles_and_adds_tables_columns_and_checks(engine):
    rev, down = _revisions()
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn, down)
        assert "account_role" not in inspect(conn).get_table_names()
        upgrade(conn, rev)
        assert rev in applied_revisions(conn)
    with engine.connect() as conn:
        tables = inspect(conn).get_table_names()
        assert {"account_role", "uom"} <= set(tables)
        assert [c["name"] for c in inspect(conn).get_columns("account_role")] == [
            "name", "root_type", "normal_side", "owner"]
        assert [c["name"] for c in inspect(conn).get_columns("uom")] == [
            "id", "company_id", "name", "category", "factor", "rounding"]
        assert {c["name"] for c in inspect(conn).get_columns("item")} >= {
            "purchase_unit", "sales_unit", "catch_weight", "code", "status", "replaced_by",
            "lot_tracked", "lot_required_on", "serial_tracked", "shelf_life_days", "min_shelf_life_days"}
        assert {c["name"] for c in inspect(conn).get_columns("party")} >= {
            "code", "phone", "tax_number", "currency", "payment_days", "on_hold", "hold_until"}
        assert {"logo_sha256", "logo_media_type"} <= {c["name"] for c in inspect(conn).get_columns("company")}
        assert "on_hold" in {c["name"] for c in inspect(conn).get_columns("supplier_payable")}
        assert {r["name"]: (r["root_type"], r["normal_side"], r["owner"])
                for r in conn.execute(select(m.account_role)).mappings()} == {
            name: (root, side, "core") for name, (root, side) in ROLES.items()}
        assert conn.execute(select(m.uom)).all() == []
        assert conn.execute(select(m.account.c.id)).all() == []  # columns a later revision adds are not there yet
        assert "ck_attachment_voucher" not in {
            r[0] for r in conn.execute(text("SELECT conname FROM pg_constraint")).all()}
        assert "on_hold" in _guarddef(conn)


def test_upgrade_on_existing_books_adds_rows_where_numbers_are_free_and_skips_taken_ones(engine):
    rev, down = _revisions()
    _at_down(engine)
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        free = ("5220", "5240", "2180")
        conn.execute(text("DELETE FROM account WHERE company_id = :c AND number = ANY(:ns)"),
                     {"c": cid, "ns": list(free)})
        # One taken number keeps an owner's own account: the upgrade must leave it alone.
        conn.execute(text("UPDATE account SET name = 'Owner Suspense' WHERE company_id = :c AND number = '1920'"),
                     {"c": cid})
        conn.execute(text("INSERT INTO item (id, company_id, name, unit, standard_rate) VALUES "
                          "('box-item', :c, 'Nails', 'box', '45.00'), ('kg-item', :c, 'Beef', 'kg', '12.00')"),
                     {"c": cid})
    before = snapshot(engine)
    with engine.begin() as conn:
        upgrade(conn, rev)
    with engine.connect() as conn:
        assert rev in applied_revisions(conn)
    after = snapshot(engine)
    for name, rows in before.items():
        if name in ("alembic_version", "plugin_install", "account"):
            continue
        assert len(after[name]) == len(rows), name
        # Every original column, including every amount, kept byte for byte.
        assert [{k: row[k] for k in old} for old, row in zip(rows, after[name])] == rows, name
    by_number = {r["number"]: r for r in after["account"] if r["company_id"] == cid}
    for number, name, root, parent, role, side in CHART_2A:
        row = by_number[number]
        want_name = "Owner Suspense" if number == "1920" else name
        assert (row["name"], row["root_type"], row["account_type"]) == (
            want_name, root, role if number in free else None)
        assert (row["is_group"], row["frozen"], row["normal_side"]) == (False, False, side)
        assert by_number[parent]["id"] == row["parent_id"]
    assert len(after["account"]) == len(before["account"]) + len(free)
    units = {r["unit"] for r in before["item"] if r["company_id"] == cid}
    assert {(r["company_id"], r["name"], r["category"], r["factor"], r["rounding"])
            for r in after["uom"]} == {(cid, u, u, "1", 2) for u in units}
    assert {r["name"]: (r["root_type"], r["normal_side"], r["owner"]) for r in after["account_role"]} == {
        name: (root, side, "core") for name, (root, side) in ROLES.items()}
    for row in after["item"]:
        assert (row["status"], row["lot_required_on"]) == ("active", "none")
        assert row["catch_weight"] is False and row["lot_tracked"] is False
        assert row["serial_tracked"] is False
        assert row["code"] is None and row["replaced_by"] is None
        assert row["purchase_unit"] is None and row["sales_unit"] is None
    for row in after["party"]:
        assert row["on_hold"] is False and row["payment_days"] is None and row["hold_until"] is None
    for row in after["company"]:
        assert row["logo_sha256"] is None and row["logo_media_type"] is None
    for row in after["supplier_payable"]:
        assert row["on_hold"] is False
    with engine.connect() as conn:
        for company in conn.execute(select(m.company.c.id)).scalars():
            assert ledger.verify_chain(conn, company) is None, company
    with engine.begin() as conn:
        upgrade(conn, core_head())


def test_downgrade_on_existing_books_returns_the_schema_and_the_rows(engine):
    rev, down = _revisions()
    _at_down(engine)
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        conn.execute(text("DELETE FROM account WHERE company_id = :c AND number = ANY(:ns)"),
                     {"c": cid, "ns": [n for n, *_ in CHART_2A]})
        guard_before = _guarddef(conn)
    before = snapshot(engine)
    with engine.begin() as conn:
        upgrade(conn, rev)
    with engine.connect() as conn:
        assert len(conn.execute(select(m.account_role)).all()) == 27
    with engine.begin() as conn:
        _downgrade(conn, rev, down)
    with engine.connect() as conn:
        assert applied_revisions(conn) == {r["version_num"] for r in before["alembic_version"]}
        assert _guarddef(conn) == guard_before
        tables = inspect(conn).get_table_names()
        assert "account_role" not in tables and "uom" not in tables
        assert "purchase_unit" not in {c["name"] for c in inspect(conn).get_columns("item")}
        assert "payment_days" not in {c["name"] for c in inspect(conn).get_columns("party")}
        assert "logo_sha256" not in {c["name"] for c in inspect(conn).get_columns("company")}
        assert "on_hold" not in {c["name"] for c in inspect(conn).get_columns("supplier_payable")}
        assert "ck_attachment_voucher" in {r[0] for r in conn.execute(
            text("SELECT conname FROM pg_constraint")).all()}
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(text("INSERT INTO account (id, company_id, number, name, root_type, account_type, "
                              "is_group, frozen, normal_side) VALUES ('x', :c, '8000', 'X', 'asset', "
                              "'suspense', false, false, 'debit')"), {"c": cid})
    assert snapshot(engine) == before


def test_downgrade_on_empty_books_returns_the_schema(engine):
    rev, down = _revisions()
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn, down)
        upgrade(conn, rev)
        _downgrade(conn, rev, down)
        assert applied_revisions(conn) == {down}
        tables = inspect(conn).get_table_names()
        assert "account_role" not in tables and "uom" not in tables
        assert "ck_attachment_voucher" in {r[0] for r in conn.execute(
            text("SELECT conname FROM pg_constraint")).all()}


def test_a_backup_at_the_parent_revision_restores_and_upgrades(engine, tmp_path, pg_new):
    rev, down = _revisions()
    _at_down(engine)
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        conn.execute(text("DELETE FROM account WHERE company_id = :c AND number = ANY(:ns)"),
                     {"c": cid, "ns": [n for n, *_ in CHART_2A]})
    before = snapshot(engine)
    br.backup(engine, tmp_path / "b")
    target = pg_new()
    result = ru.restore(tmp_path / "b", target)
    assert result.recorded.core == down and result.migrated.core == core_head()
    restored = open_target(target)
    try:
        check_installed(restored)
        after = snapshot(restored)
        for name, rows in before.items():
            if name in ("alembic_version", "plugin_install"):
                continue
            if name == "currency":
                # On the way to head the currency rows become ISO 4217's: every old code keeps its places.
                assert_currency_rows_upgraded(after[name], rows)
                continue
            if name == "account":
                assert len(after[name]) == len(rows) + len(CHART_2A), name
                continue
            assert len(after[name]) == len(rows), name
            assert [{k: row[k] for k in old} for old, row in zip(rows, after[name])] == rows, name
        by_number = {r["number"]: r for r in after["account"] if r["company_id"] == cid}
        for number, name, root, parent, role, side in CHART_2A:
            assert (by_number[number]["name"], by_number[number]["account_type"]) == (name, role)
        units = {r["unit"] for r in before["item"]}
        assert {r["name"] for r in after["uom"]} == units
        roles = {r["name"]: dict(r) for r in after["account_role"]}
        core = {name for name, r in roles.items() if r["owner"] == "core"}
        assert core == set(ROLES)
        # every other role is one that an app declares, held by that app with its root and side
        assert {name: (r["owner"], r["root_type"], r["normal_side"])
                for name, r in roles.items() if name not in core} == app_roles()
    finally:
        restored.dispose()
    assert snapshot(engine) == before
