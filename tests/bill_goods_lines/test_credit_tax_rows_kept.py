"""A posted supplier credit keeps its tax rows.

tax_0006 adds the owner type `supplier_credit_line` to the check of `tax_line_tax` and teaches the delete trigger
of the link rows that owner. On PostgreSQL a raw delete of a posted credit's link row is refused. On both kinds of
books an update leaves every stored tax row as it was.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from erpclaw_core import books_update
from erpclaw_core import models as m
from erpclaw_core.plugins import REGISTRY
from erpclaw_tax import compute
from erpclaw_tax import tables_lines as lt

from test_credit_on_taxed_bill import Books


@pytest.fixture
def books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    made = Books(engine)
    made.set_up()
    made.tax("ADD10", "10")
    number = made.order("10", "10.00", "ADD10")
    made.receive(number, "10")
    made.credit(made.bill(number, "10", "ADD10"), "2")
    return made


def _rows(engine):
    with engine.connect() as conn:
        return (sorted(tuple(r) for r in conn.execute(select(lt.tax_line)).all()),
                sorted(tuple(r) for r in conn.execute(select(lt.tax_line_tax)).all()))


def test_tax_0006_follows_tax_0005():
    versions = Path(compute.__file__).parent / "migrations" / "versions"
    spec = importlib.util.spec_from_file_location("tax_0006_check", versions / "tax_0006_supplier_credit_lines.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert (module.revision, module.down_revision) == ("tax_0006", "tax_0005")


def test_a_raw_delete_of_a_posted_credits_tax_link_is_refused(books):
    if books.engine.dialect.name != "postgresql":
        pytest.skip("the delete triggers are PostgreSQL revisions")
    with books.engine.connect() as conn:
        links = conn.execute(select(lt.tax_line_tax.c.id).where(
            lt.tax_line_tax.c.owner_type == "supplier_credit_line")).scalars().all()
    assert len(links) == 1
    before = _rows(books.engine)
    for statement in ("DELETE FROM tax_line_tax WHERE owner_type = 'supplier_credit_line'",
                      "DELETE FROM tax_line WHERE voucher_type = 'supplier_credit'"):
        with pytest.raises(DBAPIError, match="DELETE refused"):
            with books.engine.begin() as conn:
                conn.execute(text(statement))
    assert _rows(books.engine) == before


def test_an_update_leaves_every_stored_tax_row_as_it_was(books, runtime_login):
    before = _rows(books.engine)
    assert any(row[2] == "supplier_credit_line" for row in before[1])
    with books.engine.begin() as conn:  # the record an engine before this change wrote
        for name in ("tax", "purchases"):
            conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == name).values(
                manifest_digest="0" * 64))
    assert books_update.update(books.engine, make_url(runtime_login).username)["updated"] is True
    assert _rows(books.engine) == before
    assert REGISTRY.plugins["tax"] is not None
