"""Guard: every table carries the company, except the global tables listed here.

DB-less: loading the plugins puts every plugin table on the shared metadata,
and the scan reads that metadata only. It opens no database.

`alembic_version` (the migration history) is Alembic-managed and never in
metadata: out of the guard's reach by construction, so it is named here, not in
the list. The outbox is not global: `outbox` carries the company.
"""
from __future__ import annotations

from sqlalchemy import Column, MetaData, String, Table

# Tables that are global on purpose, each with its reason. Names tables, never
# columns: a listed table that gains the company fails loudly, and the list is
# then shortened.
GLOBAL_TABLES = frozenset({
    # the company table itself; a company row cannot carry its own company id (core/models.py:40-61)
    "company",
    # ISO reference data shared by all companies (code primary key, core/models.py:29-36)
    "currency",
    # a person belongs to the books; rights live per company in principal_grant (core/models.py:427-441; :479:
    # `a permission on one company; there is no global grant`)
    "principal",
    # codes belong to a principal, never to a company (:443-455)
    "principal_sign_in",
    # sessions belong to a principal (:457-477)
    "principal_session",
    # installs are per books, not per company (core/setup.py:189,206; the table, core/models.py:620-632)
    "plugin_install",
    # outside-app approvals are per books, like the installs they allow (core/models.py)
    "app_approval",
    # the one-row ownership mark (core/db.py:195-202)
    "erpclaw_books",
    # the one-row books id (core/db.py:204-215)
    "books_identity",
    # the account roles as data: the role catalogue is per installation, one owner for
    # each role; the link from an account to its role stays on the company's own account row, so each
    # company still picks its own account for a role
    "account_role",
})


def tables_without_company(md) -> list[str]:
    """Every table on the metadata without a `company_id` column, sorted."""
    return sorted(name for name, table in md.tables.items() if "company_id" not in table.c)


def company_offenders(md, global_tables: frozenset = GLOBAL_TABLES) -> list[str]:
    """Unlisted tables without the company, sorted: the guard's offenders."""
    return [name for name in tables_without_company(md) if name not in global_tables]


def stale_globals(md, global_tables: frozenset = GLOBAL_TABLES) -> list[str]:
    """Listed tables that carry the company now, sorted: the list must shrink."""
    return sorted(name for name in global_tables
                  if name in md.tables and "company_id" in md.tables[name].c)


def test_the_merged_tree_carries_the_company_except_the_global_tables() -> None:
    from erpclaw_core.db import metadata
    from erpclaw_core.plugins import load_plugins

    load_plugins()
    offenders = company_offenders(metadata)
    assert offenders == [], (
        f"{len(offenders)} tables carry no company_id: {', '.join(offenders)}. "
        "Every table carries the company, except the short list of global tables this test names."
    )
    stale = stale_globals(metadata)
    assert stale == [], (
        f"{len(stale)} listed tables carry company_id now: {', '.join(stale)}. Shorten GLOBAL_TABLES."
    )
    assert tables_without_company(metadata) == sorted(GLOBAL_TABLES)
    assert "company_id" in metadata.tables["sales_invoice_line"].c
    assert "company_id" in metadata.tables["dimension_value"].c
    assert "company_id" not in metadata.tables["plugin_install"].c


def _scratch(*specs: tuple[str, bool]) -> MetaData:
    """A scratch metadata: (table name, whether it carries `company_id`)."""
    md = MetaData()
    for name, has_company in specs:
        columns = [Column("id", String(36), primary_key=True)]
        if has_company:
            columns.append(Column("company_id", String(36)))
        Table(name, md, *columns)
    return md


def test_a_planted_table_with_the_company_passes() -> None:
    md = _scratch(("planted_clean", True))
    assert company_offenders(md) == []
    assert stale_globals(md) == []


def test_a_planted_unlisted_table_without_the_company_fails_with_its_name() -> None:
    md = _scratch(("planted_clean", True), ("planted_offender", False))
    assert company_offenders(md) == ["planted_offender"]


def test_a_planted_listed_table_without_the_company_passes() -> None:
    md = _scratch(("planted_offender", False), ("company", False))
    assert company_offenders(md) == ["planted_offender"]


def test_a_planted_listed_table_with_the_company_is_stale() -> None:
    md = _scratch(("company", True))
    assert company_offenders(md) == []
    assert stale_globals(md) == ["company"]
