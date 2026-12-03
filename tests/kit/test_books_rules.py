"""Check 5 on the engine's own writes, and on planted writes that break its rules.

For each scenario of a write that moves money, through the card: each new posting balances, the chain is whole, the
trial balance is zero, and only the plugin's tables, the core's and its declared services changed. (Owner: the core;
level 3, the contract kit.)
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select, update

from erpclaw_core import models as m
from erpclaw_core.common import new_id, now
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract, moves_money
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_plugin_kit import check_books_rules
from erpclaw_plugin_kit.target import Target
from service_plugins import install  # tests/ is on the path
from test_plugins import plug
from tests.kit.kit_helpers import one

load_plugins()

MONEY = sorted(n for n, c in REGISTRY.contracts.items() if c.effect != "read" and moves_money(c))


def test_check_5_lists_every_write_that_moves_money():
    assert MONEY, "the registry holds no write that moves money"


@pytest.mark.parametrize("name", MONEY)
def test_check_5_passes_for_a_write_that_moves_money(request, engine, name):
    assert check_books_rules.run(one(name, request), engine) == []


# --- planted writes ------------------------------------------------------------------------------------------------

class _Act(Input):
    text: str = "x"


def _preview(ctx, inp) -> Preview:
    sh = Shown(ctx.currency)
    sh.title("Planted reach")
    sh.book("Nothing posted.")
    return Preview(sh.card(), "t")


def _commit_far(ctx, inp: _Act, key: str) -> Result:
    """Change a table of a plugin this plugin does not reach: a draft sales invoice's key, under a fresh value."""
    from erpclaw_sales.tables import invoice as sales_invoice

    row = ctx.conn.execute(select(sales_invoice.c.id).where(sales_invoice.c.status == "draft")
                           .limit(1)).scalar_one()
    ctx.conn.execute(update(sales_invoice).where(sales_invoice.c.id == row)
                     .values(submit_operation_key=new_id()))
    return Result("Reached.")


REACH = WriteContract("reach_far_table", "reach1", "write", "Planted.", _Act, preview=_preview,
                      commit=_commit_far, find_by_operation_key=lambda ctx, key: None,
                      read_set=lambda ctx, inp: [], moves_money=True)


def _commit_unbalanced(ctx, inp: _Act, key: str) -> Result:
    """A posting whose lines do not balance, written past the posting rule: the check reads it anyway."""
    company = ctx.company_id
    seq = ctx.conn.execute(select(func.max(m.posting.c.seq)).where(m.posting.c.company_id == company)).scalar() + 1
    pid = new_id()
    ctx.conn.execute(m.posting.insert().values(
        id=pid, company_id=company, seq=seq, posting_date=date(2026, 10, 26), voucher_type="planted",
        voucher_id=new_id(), created_at=now(), created_by="planted", prev_hash="0" * 64, hash="1" * 64,
        hash_format=2, ledger="general"))
    accounts = ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == company, m.account.c.is_group.is_(False),
        m.account.c.account_type.not_in(("receivable", "payable"))).order_by(m.account.c.number).limit(2)).scalars()
    first, second = list(accounts)
    rows = [(first, Decimal("1.00"), Decimal("0.00")), (second, Decimal("0.00"), Decimal("0.50"))]
    for line_no, (account, debit, credit) in enumerate(rows, 1):
        ctx.conn.execute(m.ledger_entry.insert().values(
            id=new_id(), company_id=company, posting_id=pid, line_no=line_no, account_id=account,
            debit=debit, credit=credit, currency="USD", rate=Decimal("1"), functional_currency="USD",
            functional_debit=debit, functional_credit=credit, kind="measured"))
    return Result("Unbalanced.")


TILTED = WriteContract("tilt_a_posting", "tilt1", "write", "Planted.", _Act, preview=_preview,
                       commit=_commit_unbalanced, find_by_operation_key=lambda ctx, key: None,
                       read_set=lambda ctx, inp: [], moves_money=True)


def _planted_target(name: str, contract: str) -> Target:
    return Target(plugin=REGISTRY.plugins[name], scenarios={contract: lambda engine: ({"text": "x"}, "")},
                  upgrades=[], loaded_alone=False)


def test_check_5_names_a_table_of_a_plugin_the_write_does_not_reach(engine, monkeypatch):
    install(monkeypatch, engine, plug("reach1", contracts=[REACH]))
    problems = check_books_rules.run(_planted_target("reach1", REACH.name), engine)
    assert any("sales_invoice" in p for p in problems), problems


def test_check_5_reads_a_posting_that_does_not_balance(engine, monkeypatch):
    install(monkeypatch, engine, plug("tilt1", contracts=[TILTED]))
    problems = check_books_rules.run(_planted_target("tilt1", TILTED.name), engine)
    assert any("does not balance" in p for p in problems), problems
