"""Check 6 on planted writes: one that keeps its word, and two that break it.

A write that says it moves no money shows no amount in its card's books section and changes no money table. The
engine's own writes keep their standing gate; this file plants the failures. (Owner: the core; level 3, the
contract kit.)
"""
from __future__ import annotations

from decimal import Decimal
from typing import Literal

import pytest
from sqlalchemy import select, update

from erpclaw_core import ledger, models as m
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_plugin_kit import check_no_money
from erpclaw_plugin_kit.target import Target
from service_plugins import install  # tests/ is on the path
from test_plugins import plug

load_plugins()


class _Act(Input):
    act: Literal["nothing", "rename", "post", "shown"]


def _preview(ctx, inp: _Act) -> Preview:
    sh = Shown(ctx.currency)
    sh.title("Planted no-money")
    if inp.act == "shown":
        sh.book(f"Posts {sh.amount('1.00')} to the books.")
    else:
        sh.book("Nothing posted.")
    return Preview(sh.card(), "t")


def _commit(ctx, inp: _Act, key: str) -> Result:
    if inp.act == "rename":
        row = ctx.conn.execute(select(m.party.c.id).limit(1)).scalar_one()
        ctx.conn.execute(update(m.party).where(m.party.c.id == row).values(city="York"))
    elif inp.act == "post":
        first, second = ctx.conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == ctx.company_id, m.account.c.is_group.is_(False),
            m.account.c.account_type.not_in(("receivable", "payable"))).order_by(
            m.account.c.number).limit(2)).scalars()
        ledger.post(ctx, ctx.today, "journal", key,
                    [ledger.Line(first, debit=Decimal("1")), ledger.Line(second, credit=Decimal("1"))])
    return Result("Done.")


QUIET = WriteContract("quiet_change", "quiet1", "write", "Planted.", _Act, preview=_preview, commit=_commit,
                      find_by_operation_key=lambda ctx, key: None, read_set=lambda ctx, inp: [], moves_money=False)


def _target(act: str) -> Target:
    return Target(plugin=REGISTRY.plugins["quiet1"], scenarios={QUIET.name: lambda engine: ({"act": act}, "")},
                  upgrades=[], loaded_alone=False)


@pytest.fixture
def planted(engine, monkeypatch):
    install(monkeypatch, engine, plug("quiet1", contracts=[QUIET]))
    return engine


@pytest.mark.parametrize("act", ["nothing", "rename"])
def test_check_6_passes_a_write_that_keeps_its_word(planted, act):
    assert check_no_money.run(_target(act), planted) == []


def test_check_6_names_a_write_that_says_no_money_and_posts(planted):
    problems = check_no_money.run(_target("post"), planted)
    assert any("posting" in p or "ledger_entry" in p for p in problems), problems


def test_check_6_names_a_card_whose_books_section_shows_amounts(planted):
    problems = check_no_money.run(_target("shown"), planted)
    assert any("books section shows amounts" in p for p in problems), problems
