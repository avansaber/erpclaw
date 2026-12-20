"""Shared by the service backup tests: new databases for restore (removed afterwards), older books, and the check that
nothing was published."""
from __future__ import annotations

import secrets
import uuid

import pytest
from sqlalchemy import MetaData, create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from conftest import IS_SQLITE_RUN, PG_URL, drop_everything
from erpclaw_core import backup as bk, files
from erpclaw_core.db import OWNER_MARK, make_engine
from erpclaw_core.migrate import upgrade

ADMIN = make_url(PG_URL).set(database="postgres")
NOW = "2026-10-26 12:00:00+00:00"
_MADE: list[str] = []

# Each minimum includes the requirements inherited from earlier plugin revisions.
# Both initial branches reference core 0004's item; sales_0004 also references
# core 0019's customer_opening_receivable.
PLUGIN_MINIMUM_CORE = {
    "sales_0001": "0004",
    "sales_0002": "0004",
    "sales_0003": "0004",
    "sales_0004": "0019",
    "stock_0001": "0004",
    "stock_0002": "0004",
    "stock_0003": "0004",
}

# Seeded tables the shared upgrade comparison skips, each with its one-line reason: their seed is proven
# by the migration's own test file, not by the matrix.
SEEDED_TABLES_SKIPPED = {
    "account_role": "the role registry seed is proven by the migration's own test file",
    "uom": "the base-unit seed is proven by the migration's own test file",
}


def core_schema_revision() -> str:
    """The 3.x core-schema revision, from its migration file's own header (never a literal: the merge
    renames the file to the next free number)."""
    import re

    from erpclaw_core.migrate import CORE_VERSIONS

    [path] = sorted(CORE_VERSIONS.glob("*_3x_core_schema.py"))
    return re.search(r"^revision = '([0-9a-z_]+)'", path.read_text(), re.M).group(1)


def skip_incompatible(core: str, *plugins: str) -> None:
    for revision in plugins:
        minimum = PLUGIN_MINIMUM_CORE[revision]
        if core < minimum:
            pytest.skip(f"{revision} requires core {minimum}; requested {core}")


def new_target(runtime_role=None) -> bk.NewPostgresDatabase:
    name = f"restored_{secrets.token_hex(4)}_test"
    _MADE.append(name)
    return bk.NewPostgresDatabase(PG_URL, name, runtime_role)


def open_target(target: bk.NewPostgresDatabase):
    return make_engine(make_url(target.server_url).set(database=target.name).render_as_string(hide_password=False))


def databases(pattern: str) -> list[str]:
    admin = create_engine(ADMIN, poolclass=NullPool)
    try:
        with admin.connect() as c:
            return list(c.exec_driver_sql("SELECT datname FROM pg_database WHERE datname LIKE %(p)s",
                                          {"p": pattern}).scalars())
    finally:
        admin.dispose()


def nothing_published(target: bk.NewPostgresDatabase) -> None:
    """No database under the final name, no staging database left, no file root and no file staging."""
    assert databases(target.name) == []
    assert databases("erpclaw\\_restore\\_%") == []
    assert not (files.files_dir() / files.root_name(target.name)).exists()
    base = files.files_dir()
    assert not (base.is_dir() and list(base.glob(f"{files.RESTORE_PREFIX}*")))


def drop_made() -> None:
    if IS_SQLITE_RUN:  # no PostgreSQL restore databases are made on a file books run
        _MADE.clear()
        return
    admin = create_engine(ADMIN, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        with admin.connect() as c:
            names = _MADE + list(c.exec_driver_sql(
                "SELECT datname FROM pg_database WHERE datname LIKE 'erpclaw_restore_%%'").scalars())
            for n in names:
                c.exec_driver_sql(f'DROP DATABASE IF EXISTS "{n}" WITH (FORCE)')
    finally:
        admin.dispose()
    _MADE.clear()


@pytest.fixture
def pg_new():
    """New PostgreSQL databases for restore, each removed when the test ends."""
    yield new_target
    drop_made()


def older_books(engine, core: str = "0004", *, populated: bool = True) -> None:
    """Books as an engine at an older core revision (0004 by default) with the sales plugin's first revision left
    them: the mark, two companies, a customer, an item and the sales plugin's install record at an older version.
    With populated=False, make only the schema and its seeded currencies: no ownership mark or books identity.
    Those alone would make even books with no companies ineligible for the ledger-format migration.
    """
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn, core)
        upgrade(conn, "sales_0001")
        if not populated:
            return
        conn.execute(text("INSERT INTO erpclaw_books VALUES (:m)"), {"m": OWNER_MARK})
        if core >= "0006":
            conn.execute(text("INSERT INTO books_identity VALUES (1, :id)"), {"id": str(uuid.uuid4())})
        for cid, name, cur in (("c1", "Old Co", "USD"), ("c2", "Old Ltd", "GBP")):
            conn.execute(text("INSERT INTO company (id, name, functional_currency, fiscal_year_start_month, "
                              "created_at) VALUES (:id, :n, :c, 4, :now)"),
                         {"id": cid, "n": name, "c": cur, "now": NOW})
            conn.execute(text("INSERT INTO posting_chain_head (company_id, last_seq, last_hash) VALUES (:id, 0, :g)"),
                         {"id": cid, "g": "0" * 64})  # an empty chain, as a new company's
        conn.execute(text("INSERT INTO party (id, company_id, kind, name, email, city) "
                          "VALUES ('p1', 'c1', 'customer', 'Acme Corp', 'ap@acme.test', 'Denver')"))
        conn.execute(text("INSERT INTO item (id, company_id, name, unit, standard_rate) "
                          "VALUES ('i1', 'c1', 'Bolt', 'unit', '2.50')"))
        conn.execute(text("INSERT INTO plugin_install (name, version, kind, installed_at, manifest_digest, "
                          "artifact_digest, after_core_revision, status) VALUES ('sales', '0.0.0', "
                          "'business-module', :now, :d, :d, '0004', 'installed')"), {"now": NOW, "d": "0" * 64})


def snapshot(engine_or_conn) -> dict[str, list[dict]]:
    """Independent, physical row comparison, including every text money value and every control table."""
    if hasattr(engine_or_conn, "connect"):
        with engine_or_conn.connect() as conn:
            return snapshot(conn)
    conn = engine_or_conn
    schema = MetaData()
    schema.reflect(conn)
    return {t.name: [dict(r) for r in conn.execute(select(t).order_by(*t.primary_key.columns)).mappings()]
            for t in schema.tables.values()}


_MISSING = object()  # a default no old row is checked with; the row comparison names the column


def _plain_default(default: str | None, nullable: bool):
    """A column default as old rows hold it after the upgrade: None for a nullable column with no default,
    each plain literal parsed, _MISSING for anything else (a call, a sequence, a volatile value)."""
    if default is None:
        return None if nullable else _MISSING
    s = default.strip()
    if s.startswith("'"):
        out: list[str] = []
        i = 1
        while i < len(s):
            if s[i] == "'":
                if i + 1 < len(s) and s[i + 1] == "'":
                    out.append("'")
                    i += 2
                else:
                    return "".join(out)
            else:
                out.append(s[i])
                i += 1
        return _MISSING
    word = s.split("::")[0].strip().lower()
    if word == "true":
        return True
    if word == "false":
        return False
    if word == "null":
        return None
    try:
        return int(word)
    except ValueError:
        return _MISSING


def with_server_defaults(upgraded, table: str, rows: list[dict]) -> list[dict]:
    """Each row with the columns `table` gained since the backup, as the migration leaves them on old rows:
    each server default as the rows hold it, None for a nullable column with no default. A column with no
    plain value is left out, so the row comparison names it as today."""
    if not rows:
        return rows
    inspector = upgraded if hasattr(upgraded, "get_columns") else inspect(upgraded)
    old = set(rows[0])
    defaults = {}
    for column in inspector.get_columns(table):
        if column["name"] in old:
            continue
        value = _plain_default(column.get("default"), column["nullable"])
        if value is not _MISSING:
            defaults[column["name"]] = value
    if not defaults:
        return list(rows)
    return [dict(row, **defaults) for row in rows]


def upgradeable_books(engine, core="0015", sales="sales_0002", stock=None) -> None:
    """Real demo history in a schema made at a supported older revision, with its own column lists.

    Keep the requested plugin branches, and the sales_quotes branch sales needs beside sales. The old
    schema's constraints remain active; plugin transition triggers are suspended while copying the fixture's
    state, as opposed to replaying its business operations.
    """
    source = snapshot(engine)
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn, core)
        upgrade(conn, sales)
        if stock:
            upgrade(conn, stock)
        # Sales needs sales_quotes installed and enabled; without its
        # branch and install row the restored books do not open. Its one
        # revision only references company, currency, party and item, so it
        # builds at every core this helper is asked for.
        upgrade(conn, "sales_quotes@head")
        schema = MetaData()
        schema.reflect(conn)
        for t in schema.sorted_tables:
            if t.name in ("alembic_version", "currency", "account_role"):
                # Version rows, the ISO list and the role registry: the migrations write them, so the
                # copy leaves them (a same-revision copy would otherwise duplicate the seed).
                continue
            rows = [{c.name: r[c.name] for c in t.columns} for r in source[t.name]]
            if t.name == "plugin_install":
                keep = {"sales", "sales_quotes"} | ({"stock"} if stock else set())
                rows = [dict(r, version="0.0.0", manifest_digest="0" * 64, artifact_digest="0" * 64)
                        for r in rows if r["name"] in keep]
            if t.name == "account" and core < "0015":
                rows = [r for r in rows if r["account_type"] not in
                        ("opening_balance", "stock_adjustment", "stock_write_off")]
            if t.name == "account" and core < core_schema_revision():
                # The 3.x core-schema revision's roles do not exist yet: copied chart rows that carry
                # them keep their numbers with no role, as in books whose owner already holds those
                # numbers. The upgrade then skips them, as it skips any taken number.
                new_roles = {"purchase_price_variance", "standard_cost_variance", "credit_card",
                             "opening_clearing", "suspense", "provider_clearing", "provider_fees",
                             "provider_chargebacks"}
                rows = [dict(r, account_type=None) if r["account_type"] in new_roles else r for r in rows]
            plugin = t.name.startswith(("sales_", "stock_"))
            if plugin:
                conn.exec_driver_sql(f'ALTER TABLE "{t.name}" DISABLE TRIGGER USER')
            # A FIFO root layer names itself as its group. Copy roots before the other layers of each group.
            ordered = (sorted(rows, key=lambda r: (r["group_id"] != r["id"], r["id"]))
                       if t.name == "stock_layer" else bk._restore_order(t, rows))
            for row in ordered:
                conn.execute(t.insert().values(**row))
            if plugin:
                conn.exec_driver_sql(f'ALTER TABLE "{t.name}" ENABLE TRIGGER USER')
        if core < core_schema_revision():
            _hold_chart_numbers(conn)


def _hold_chart_numbers(conn) -> None:
    """The 3.x chart numbers as an owner's own taken rows (no roles): books at an older core cannot hold
    the new roles, so every such number arrives taken and the upgrade skips it, keeping exact row counts.
    The upgrade's own insert path (free numbers gain rows with roles) is covered by the revision's own
    test file, not by the shared matrix."""
    for number, name, root, parent, side in (("5220", "Purchase Price Variance", "expense", "5000", "debit"),
                                             ("5240", "Standard Cost Variance", "expense", "5000", "debit"),
                                             ("2180", "Credit Card Payable", "liability", "2000", "credit"),
                                             ("1910", "Temporary Opening", "asset", "1000", "debit"),
                                             ("1920", "Suspense", "asset", "1000", "debit")):
        conn.execute(text("INSERT INTO account (id, company_id, number, name, root_type, account_type, "
                           "is_group, parent_id, frozen, normal_side) SELECT gen_random_uuid()::text, c.id, "
                           ":number, :name, :root, NULL, false, p.id, false, :side FROM company c JOIN account p "
                           "ON p.company_id = c.id AND p.number = :parent WHERE NOT EXISTS (SELECT 1 FROM account a "
                           "WHERE a.company_id = c.id AND a.number = :number)").bindparams(
                               number=number, name=name, root=root, parent=parent, side=side))


UPGRADE_AUDIT_ACTIONS = ("currency_not_added", "currency_kept")  # the ISO currency revision's own audit rows


def _iso_currency_revision():
    import importlib.util

    from erpclaw_core.migrate import CORE_VERSIONS

    [path] = sorted(CORE_VERSIONS.glob("*_iso_currency_rows.py"))
    spec = importlib.util.spec_from_file_location("iso_currency_rows_revision", path)
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    return revision


def assert_currency_rows_upgraded(after_rows: list[dict], before_rows: list[dict], audit_rows: list[dict] = ()) -> None:
    """At head the currency rows are the ISO currency revision's (ISO 4217's names and codes), and every code the books
    held before keeps its minor units, so no stored amount changes its scale. The 0028 seed's own names do not survive.
    Two differences by book are the revision's own, each with its audit row (audit_rows: the restored audit log): a
    code of ISO's list that a scale check of these books does not accept is not added (currency_not_added), and CNH or
    ZIG is kept where a row of the books names it (currency_kept). With no such audit row, every ISO code is there and
    neither CNH nor ZIG is."""
    import json

    revision = _iso_currency_revision()
    iso = {code: (name, units) for code, name, units in revision.CURRENCIES}
    not_added, kept = set(), set()
    for row in audit_rows:
        if row.get("actor") == "upgrade" and row.get("action") == "currency_not_added":
            not_added |= set(json.loads(row["detail"])["codes"])
        elif row.get("actor") == "upgrade" and row.get("action") == "currency_kept":
            kept.add(json.loads(row["detail"])["code"])
    assert not_added <= set(iso) - {r["code"] for r in before_rows}, ("codes not added", sorted(not_added))
    assert kept <= set(revision.NOT_ISO), ("codes kept", sorted(kept))
    before = {row["code"]: (row["name"], row["minor_units"]) for row in before_rows}
    expected = {code: v for code, v in iso.items() if code not in not_added} | {code: before[code] for code in kept}
    after = {row["code"]: (row["name"], row["minor_units"]) for row in after_rows}
    assert after == expected, ("currency", sorted(set(after.items()) ^ set(expected.items()))[:12])
    for row in before_rows:
        if row["code"] not in revision.NOT_ISO:
            assert after[row["code"]][1] == row["minor_units"], row["code"]


def assert_audit_kept_with_upgrade_rows(after_rows: list[dict], before_rows: list[dict]) -> None:
    """Every audit row of the books survives byte for byte, and the only rows the upgrade adds are the ISO currency
    revision's own (actor upgrade, currency_not_added or currency_kept), one for each company and key."""
    from collections import Counter

    columns = sorted(before_rows[0]) if before_rows else None  # the backup's columns; head may add more

    def key(row):
        return tuple((k, str(row[k])) for k in (columns or sorted(row)))

    left = Counter(map(key, before_rows))
    added = []
    for row in after_rows:
        if left[key(row)]:
            left[key(row)] -= 1
        else:
            added.append(row)
    assert not +left, "audit_log: a row of the books did not survive"
    assert all(r["actor"] == "upgrade" and r["action"] in UPGRADE_AUDIT_ACTIONS for r in added), (
        "audit_log", sorted((r["actor"], r["action"]) for r in added))
    assert len({(r["company_id"], r["id"]) for r in added}) == len(added), "audit_log: a repeated upgrade row"
