"""The no-money gate accepts the removal of a draft document's own rows, and nothing more.

The limits: only rows that disappear are exempt, a changed or added row is
checked as before; a row is exempt only when, in the before-snapshot, it was a draft or belonged to one through a
foreign key or a voucher reference; the ledger, payables, receivables, bank, stock and allocation tables are never
exempt. Planted writes say they move no money and go through the real card path, as in test_moves_money.
"""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Literal

import pytest
from sqlalchemy import delete, select, text, update

from erpclaw_core import approvals, backup as bk, models as m
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.plugins import REGISTRY
from erpclaw_purchases import tables as t
from service_plugins import install  # tests/ is on the path
from test_moves_money import NEVER_EXEMPT, _removed_drafts_left_out, approve_leaves_money, no_money_snapshot
from test_plugins import plug
from conftest import empty_books


SUPPLIER = "Lakeside Paper Supply"
# the database refuses to delete a submitted bill or its lines; the planted write lifts these two guards inside its own
# transaction only, so that the gate itself has to catch the removal
DELETE_GUARDS = (("purchase_bill", "purchase_bill_delete"), ("purchase_bill_line", "purchase_bill_line_no_change"))


def _run(engine, name: str, args: dict):
    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _bill(engine, submit: bool) -> str:
    _run(engine, "add_supplier", {"name": SUPPLIER})
    out = _run(engine, "record_bill", {"supplier": SUPPLIER, "date": "2026-10-16",
                                        "lines": [{"account": "Electricity", "amount": "250.00"}], "submit": submit})
    return out.data["number"]


def _bill_rows(engine, number: str) -> tuple[int, int]:
    with engine.connect() as conn:
        ids = conn.execute(select(t.purchase_bill.c.id).where(t.purchase_bill.c.number == number)).scalars().all()
        lines = conn.execute(select(t.purchase_bill_line.c.id).where(t.purchase_bill_line.c.bill_id.in_(ids))).all()
    return len(ids), len(lines)


# --- a planted write that says it moves no money and removes a bill's rows -----------------------------------------

class _Remove(Input):
    act: Literal["submitted_bill", "draft_and_head", "draft_and_post", "draft_total"]
    bill: str


def _preview(ctx, inp) -> Preview:
    sh = Shown(ctx.currency)
    sh.title("Planted removal")
    return Preview(sh.card(), "t")


def _remove(ctx, bill_id: str) -> None:
    ctx.conn.execute(delete(t.purchase_bill_line).where(t.purchase_bill_line.c.company_id == ctx.company_id,
                                                        t.purchase_bill_line.c.bill_id == bill_id))
    ctx.conn.execute(delete(t.purchase_bill).where(t.purchase_bill.c.company_id == ctx.company_id,
                                                   t.purchase_bill.c.id == bill_id))


def _commit(ctx, inp: _Remove, key: str) -> Result:
    bill_id = ctx.conn.execute(select(t.purchase_bill.c.id).where(t.purchase_bill.c.company_id == ctx.company_id,
                                                                  t.purchase_bill.c.number == inp.bill)).scalar_one()
    if inp.act == "submitted_bill":
        for table, guard in DELETE_GUARDS:
            ctx.conn.execute(text(f"ALTER TABLE {table} DISABLE TRIGGER {guard}"))
        _remove(ctx, bill_id)
        for table, guard in DELETE_GUARDS:
            ctx.conn.execute(text(f"ALTER TABLE {table} ENABLE TRIGGER {guard}"))
    elif inp.act == "draft_total":
        ctx.conn.execute(update(t.purchase_bill).where(t.purchase_bill.c.id == bill_id)
                         .values(total=Decimal("300.00")))
    else:
        _remove(ctx, bill_id)
        if inp.act == "draft_and_head":
            ctx.conn.execute(update(m.posting_chain_head).where(m.posting_chain_head.c.company_id == ctx.company_id)
                             .values(last_hash="0" * 64))
        else:
            from erpclaw_core import ledger

            a, b = ctx.conn.execute(select(m.account.c.id).where(  # two plain accounts: no party needed
                m.account.c.company_id == ctx.company_id, m.account.c.is_group.is_(False),
                m.account.c.account_type.not_in(("receivable", "payable"))).order_by(m.account.c.number)
                .limit(2)).scalars()
            ledger.post(ctx, ctx.today, "journal", key,
                        [ledger.Line(a, debit=Decimal("1")), ledger.Line(b, credit=Decimal("1"))])
    return Result("Done.")


PLANTED = WriteContract("nomoney_remove", "nomoneyremove", "write", "Planted.", _Remove, preview=_preview,
                        commit=_commit, find_by_operation_key=lambda ctx, key: None, read_set=lambda ctx, inp: [],
                        moves_money=False)


@pytest.fixture
def planted(engine, monkeypatch):
    install(monkeypatch, engine, plug("nomoneyremove", contracts=[PLANTED]))
    return REGISTRY.contracts["nomoney_remove"]


# --- the named fixtures --------------------------------------------------------------------------------------------

def test_deleting_a_draft_bill_passes(engine):
    number = _bill(engine, submit=False)
    before = no_money_snapshot(engine)
    approve_leaves_money(engine, REGISTRY.contracts["delete_draft_bill"], {"bill": number},
                         f"Delete draft bill {number}.")
    after = no_money_snapshot(engine)
    # the draft and its line are really gone: the gate accepted their removal, it did not see nothing
    assert _bill_rows(engine, number) == (0, 0)
    assert (len(before["purchase_bill"]) - len(after["purchase_bill"]),
            len(before["purchase_bill_line"]) - len(after["purchase_bill_line"])) == (1, 1)
    assert {n: r for n, r in before.items() if not n.startswith("purchase_bill")} == \
        {n: r for n, r in after.items() if not n.startswith("purchase_bill")}


@pytest.mark.postgres_only("database triggers")
def test_deleting_a_submitted_bills_rows_fails(engine, planted):
    number = _bill(engine, submit=True)
    assert _bill_rows(engine, number) == (1, 1)
    with pytest.raises(AssertionError, match=r"it changed \['purchase_bill', 'purchase_bill_line'\]"):
        approve_leaves_money(engine, planted, {"act": "submitted_bill", "bill": number})
    assert _bill_rows(engine, number) == (0, 0)  # the write committed: the gate refused it, not the database


@pytest.mark.parametrize("act, table", [("draft_and_head", "posting_chain_head"), ("draft_and_post", "posting")])
def test_a_write_that_deletes_a_draft_and_changes_the_ledger_fails(engine, planted, act, table):
    number = _bill(engine, submit=False)
    with pytest.raises(AssertionError, match=rf"it changed \[.*'{table}'") as raised:
        approve_leaves_money(engine, planted, {"act": act, "bill": number})
    assert _bill_rows(engine, number) == (0, 0)
    assert "purchase_bill" not in str(raised.value)  # the draft's own removal is accepted, the ledger change is not


# --- the limits, one by one ----------------------------------------------------------------------------------------

def test_a_write_that_changes_a_draft_and_removes_nothing_fails(engine, planted):
    number = _bill(engine, submit=False)
    with pytest.raises(AssertionError, match=r"it changed \['purchase_bill'\]"):
        approve_leaves_money(engine, planted, {"act": "draft_total", "bill": number})


def test_every_never_exempt_name_is_a_table_of_the_books(engine):
    with engine.connect() as conn:
        assert set(NEVER_EXEMPT) <= {table.name for table in bk.books_tables(conn)}


def _row(**values) -> str:
    return json.dumps(values, separators=(",", ":"), ensure_ascii=False)


def test_only_removed_rows_of_a_draft_are_left_out(engine):
    draft = _row(id="b1", company_id="c1", currency="USD", status="draft", total="250.00")
    submitted = _row(id="b2", company_id="c1", currency="USD", status="submitted", total="80.00")
    draft_line = _row(id="l1", company_id="c1", bill_id="b1", currency="USD", amount="250.00")
    submitted_line = _row(id="l2", company_id="c1", bill_id="b2", currency="USD", amount="80.00")
    draft_tax = _row(id="x1", company_id="c1", voucher_type="supplier_bill", voucher_id="b1", amount="20.00")
    submitted_tax = _row(id="x2", company_id="c1", voucher_type="supplier_bill", voucher_id="b2", amount="6.40")
    other_company_tax = _row(id="x3", company_id="c2", voucher_type="supplier_bill", voucher_id="b1", amount="1.00")
    draft_payable = _row(id="p1", company_id="c1", status="draft", source_voucher_id="b1", amount="250.00")
    draft_stock = _row(id="s1", company_id="c1", voucher_id="b1", value="250.00")
    before = {"purchase_bill": [draft, submitted], "purchase_bill_line": [draft_line, submitted_line],
              "tax_line": [draft_tax, submitted_tax, other_company_tax], "supplier_payable": [draft_payable],
              "stock_ledger_entry": [draft_stock]}
    nothing_left = {name: [] for name in before}
    kept = _removed_drafts_left_out(engine, before, nothing_left)
    # a draft and what refers to it by key or by voucher go; a submitted bill's rows, another company's voucher
    # reference and every never-exempt table stay, whatever their status
    assert kept == {"purchase_bill": [submitted], "purchase_bill_line": [submitted_line],
                    "tax_line": [submitted_tax, other_company_tax], "supplier_payable": [draft_payable],
                    "stock_ledger_entry": [draft_stock]}
    # a draft row that is still there, changed, stays to be compared
    changed = {**before, "purchase_bill": [_row(id="b1", company_id="c1", currency="USD", status="draft",
                                                total="300.00"), submitted]}
    assert _removed_drafts_left_out(engine, before, changed)["purchase_bill"] == [draft, submitted]
