"""The runtime login keeps a draft statement's figures right when fed lines join it: it may
change the statement's line count, total and date, and still never its format or file hash."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from erpclaw_bank import tables as t
from erpclaw_core import models as m
from erpclaw_core.common import new_id
from erpclaw_core.db import make_engine

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def runtime_engine(engine, runtime_login):
    eng = make_engine(runtime_login)
    yield eng
    eng.dispose()


def _draft_statement(engine) -> str:
    with engine.connect() as conn:
        company = conn.execute(select(m.company.c.id).where(
            m.company.c.name == "Stark Manufacturing")).scalar_one()
        account = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == company, m.account.c.number == "1100")).scalar_one()
    sid = new_id()
    with engine.begin() as conn:
        conn.execute(t.statement.insert().values(
            id=sid, company_id=company, account_id=account, name="november.csv", format="csv",
            currency="USD", statement_date=date(2026, 11, 5), start_balance=None,
            end_balance=None, total_amount=Decimal("270.00"), line_count=1,
            file_sha256="7" * 64, status="draft", operation_key=None, created_at=NOW))
    return sid


def test_the_runtime_login_changes_a_statement_count_total_and_date(engine, runtime_engine):
    sid = _draft_statement(engine)
    with runtime_engine.begin() as conn:
        conn.execute(t.statement.update().where(t.statement.c.id == sid).values(
            line_count=3, total_amount=Decimal("528.00"), statement_date=date(2026, 11, 6)))
    with engine.connect() as conn:
        row = conn.execute(select(t.statement).where(t.statement.c.id == sid)).mappings().one()
    assert (row["line_count"], row["total_amount"], row["statement_date"], row["format"],
            row["file_sha256"]) == (3, Decimal("528.00"), date(2026, 11, 6), "csv", "7" * 64)


@pytest.mark.parametrize("column,value", [("name", "'feed-1100-1'"), ("account_id", "'other'"),
                                          ("start_balance", "'1.00'"), ("end_balance", "'1.00'"),
                                          ("operation_key", "'other'")])
@pytest.mark.postgres_only("roles and grants")
def test_the_runtime_login_changes_no_other_statement_column(engine, runtime_engine, column, value):
    sid = _draft_statement(engine)
    with pytest.raises(DBAPIError, match="permission denied"):
        with runtime_engine.begin() as conn:
            conn.execute(text(f"UPDATE bank_statement SET {column} = {value} WHERE id = :i"),
                         {"i": sid})
