"""The shared helpers send PostgreSQL books the statements the callers wrote themselves before the helpers existed.

Each expected text is that earlier statement. No server is needed: statements are compiled or recorded."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import Numeric, String, and_, any_, cast, func, literal, literal_column, select, text, tuple_
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, insert as pg_insert

from erpclaw_core import dialect, models as m
from erpclaw_core.db import MoneyText, _DecimalText
from erpclaw_core.ledger import CLOSING
from erpclaw_reports.shared import leaf_sums

PG = postgresql.dialect()


def _sql(clause) -> tuple[str, dict]:
    compiled = clause.compile(dialect=PG)
    return str(compiled), compiled.params


class _Recorder:
    """A PostgreSQL connection that only records what it is asked to run."""

    dialect = PG

    def __init__(self):
        self.ran = []

    def execute(self, clause, params=None):
        self.ran.append((*_sql(clause), params))
        return self

    def exec_driver_sql(self, statement, params=None):
        self.ran.append((statement, params))
        return self

    def scalar(self, clause=None):
        if clause is not None:
            self.ran.append((*_sql(clause), None))
        return "books"

    scalar_one = scalar

    def first(self):
        return None


def test_row_locks_and_upserts_are_the_same_text():
    conn, q = _Recorder(), select(m.principal)
    assert _sql(dialect.for_update(conn, q)) == _sql(q.with_for_update())
    assert _sql(dialect.for_share(conn, q)) == _sql(q.with_for_update(read=True))
    table = m.conversation_fence
    values = dict(conversation_id="c", company_id="k", generation=0)
    for arbiter in ({"index_elements": ["conversation_id"]}, {"constraint": "uq_uom_name"}, {},
                    {"index_elements": ["conversation_id"], "index_where": text("generation = 0")}):
        assert _sql(dialect.insert_on_conflict_do_nothing(conn, table, **arbiter).values(**values)) == _sql(
            pg_insert(table).values(**values).on_conflict_do_nothing(**arbiter))


def test_reads_by_ids_pairs_prefix_and_json_are_the_same_text():
    conn = _Recorder()
    rate, line = m.account.c, m.ledger_entry.c
    ids = ["a", "b"]
    [clause] = dialect.id_filters(conn, rate.id, ids)
    assert _sql(clause) == _sql(rate.id == any_(literal(ids, type_=ARRAY(String))))

    pairs = [("t", "1"), ("u", "2")]
    [clause] = dialect.pair_filters(conn, m.posting.c.voucher_type, m.posting.c.voucher_id, pairs)
    requested = func.unnest(literal(("t", "u"), type_=ARRAY(String)), literal(("1", "2"), type_=ARRAY(String))
                            ).table_valued("voucher_type", "voucher_id").render_derived()
    assert _sql(clause) == _sql(tuple_(m.posting.c.voucher_type, m.posting.c.voucher_id).in_(select(requested)))

    assert _sql(dialect.starts_with(conn, rate.name, "held-")) == _sql(rate.name.like("held-%"))
    content = m.dimension_set.c.content
    assert _sql(dialect.json_text_is(conn, content, "kind", "v")) == _sql(cast(content, JSONB)["kind"].astext == "v")
    assert _sql(dialect.json_text_in(conn, content, "kind", ids)) == _sql(cast(content, JSONB)["kind"].astext.in_(ids))

    base = select(line.account_id).where(line.company_id == "k")
    assert _sql(dialect.summed(conn, base, (line.account_id,), (line.functional_debit, line.functional_credit))) == _sql(
        select(line.account_id, func.sum(cast(line.functional_debit, Numeric)),
               func.sum(cast(line.functional_credit, Numeric))).where(line.company_id == "k").group_by(line.account_id))
    dialect.decimal_total(conn, base, line.functional_debit)
    assert conn.ran[-1][:2] == _sql(select(func.sum(cast(line.functional_debit, Numeric))).where(line.company_id == "k"))
    assert _sql(dialect.utc_today(conn)) == _sql(literal_column("(now() AT TIME ZONE 'UTC')::date"))


def test_locks_and_server_functions_are_the_same_statements():
    conn = _Recorder()
    dialect.advisory_lock(conn, 7)
    dialect.advisory_lock(conn, 8, 9)
    dialect.read_committed_isolation(conn)
    dialect.consent_lock(conn)
    dialect.named_lock(conn, 5, "app", exclusive=True)
    dialect.named_lock(conn, 5, "app", exclusive=False)
    dialect.can_withdraw_consent(conn)
    dialect.hosted_consent_withdraw(conn, "a")
    dialect.hosted_consent_commit(conn, "a", "k", "d")
    dialect.restore_withdraw_consents(conn)
    dialect.database_name(conn)
    assert [ran[0] for ran in conn.ran] == [
        "SELECT pg_advisory_xact_lock(%(k)s)",
        "SELECT pg_advisory_xact_lock(%(c)s, %(k)s)",
        "SET TRANSACTION ISOLATION LEVEL READ COMMITTED",
        "SELECT pg_advisory_xact_lock(1919511099)",
        _sql(select(func.pg_advisory_xact_lock(5, func.hashtext("app"))))[0],
        _sql(select(func.pg_advisory_xact_lock_shared(5, func.hashtext("app"))))[0],
        "SELECT to_regprocedure('public.erpclaw_hosted_consent_withdraw(text)') IS NOT NULL",
        "SELECT erpclaw_hosted_consent_withdraw(%(approval_id)s)",
        "SELECT erpclaw_hosted_consent_commit(%(approval_id)s, %(company_id)s, %(route_digest)s)",
        "SELECT erpclaw_hosted_consent_restore_withdraw()",
        "SELECT current_database()",
    ]


def test_server_books_read_money_text_as_before():
    for column_type in (MoneyText(), _DecimalText()):
        assert column_type.process_result_value("001.10", PG) == Decimal("1.10")
        assert column_type.process_result_value(None, PG) is None


class _Empty(_Recorder):
    """A recording connection whose reads find nothing."""

    def execute(self, clause, params=None):
        super().execute(clause, params)
        return self

    def scalars(self):
        return []

    def all(self):
        return []

    def __iter__(self):
        return iter([])


@pytest.mark.parametrize("tag_kind, tag_value", [(None, None), (None, "v"), ("Region", "v")])
def test_report_sums_are_the_same_statement(tag_kind, tag_value):
    conn = _Empty()
    day = date(2026, 1, 1)
    leaf_sums(SimpleNamespace(conn=conn, company_id="k"), ["a"], day, day, tag_kind=tag_kind, tag_value_id=tag_value)
    le, p, tags = m.ledger_entry, m.posting, m.dimension_set
    q = (select(le.c.account_id, func.sum(cast(le.c.functional_debit, Numeric)),
                func.sum(cast(le.c.functional_credit, Numeric)))
         .join(p, and_(p.c.id == le.c.posting_id, p.c.company_id == le.c.company_id))
         .where(le.c.company_id == "k", le.c.account_id.in_(["a"]), p.c.posting_date.between(day, day))
         .where(p.c.voucher_type != CLOSING))
    if tag_value is not None:
        content = cast(tags.c.content, JSONB)
        q = q.join(tags, and_(tags.c.id == le.c.dimension_set_id, tags.c.company_id == le.c.company_id))
        if tag_kind is None:
            pairs = func.jsonb_each_text(content).table_valued("key", "value")
            q = q.where(select(pairs.c.value).where(pairs.c.value == tag_value).exists())
        else:
            q = q.where(content[tag_kind].astext == tag_value)
    assert conn.ran[-1][:2] == _sql(q.group_by(le.c.account_id))


def test_the_sum_by_group_is_the_same_statement():
    conn = _Empty()
    account, line = m.account.c, m.ledger_entry.c
    query = select(account.number).outerjoin(m.ledger_entry, line.account_id == account.id).order_by(account.number)
    dialect.rows_summed_by(conn, query, account.id, line.debit, "posted")
    total = func.sum(cast(line.debit, Numeric)).label("posted")
    assert conn.ran[-1][:2] == _sql(select(account.number, total).outerjoin(
        m.ledger_entry, line.account_id == account.id).group_by(account.id).order_by(account.number))
