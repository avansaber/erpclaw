"""Check 7 on the engine's own writes, and on a planted write that posts twice.

For each scenario of a write: a declined card changes no table but the card's own record; then a new card approved,
and approved again with the same id and digest: the second answer is no second commit, and no table changes. (Owner:
the core; level 3, the contract kit.)
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import delete, select, update

from erpclaw_core import approvals, db, door, ledger, models as m, setup
from erpclaw_core.common import new_id
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_plugin_kit import check_refused_twice
from erpclaw_plugin_kit.target import Target
from service_plugins import install  # tests/ is on the path
from test_plugins import plug
from tests.kit.kit_helpers import all_scenarios, one
from conftest import IS_SQLITE_RUN

load_plugins()

WRITES = sorted(n for n, c in REGISTRY.contracts.items() if c.effect != "read")
# The set-up card sets up the one company of new books. Its scenario adds a pending company beside the demo books' own,
# and the door asks which company a write is for when the books hold two: its fields are played on new books.
SET_UP = "set_up_company"
# The writes the door never offers a person (its own list): the kit plays the card path through the door, so check 7
# names each of them, with the door's answer.
NEVER_OFFERED = sorted(set(WRITES) & door.NOT_OFFERED)


def test_check_7_lists_every_write():
    assert WRITES, "the registry holds no write"
    assert SET_UP in WRITES


@pytest.mark.parametrize("name", [n for n in WRITES if n != SET_UP and n not in NEVER_OFFERED])
def test_check_7_passes_for_a_write(request, engine, name):
    if IS_SQLITE_RUN and name in ("add_person", "change_person", "remove_person"):
        # People-change proposals refuse on file books (one person); check 7 names them there instead.
        pytest.skip(f"people-change scenario on file books: {name}")
    assert check_refused_twice.run(one(name, request), engine) == []


@pytest.mark.parametrize("name", NEVER_OFFERED)
def test_check_7_names_a_write_the_door_never_offers(request, engine, name):
    problems = check_refused_twice.run(one(name, request), engine)
    assert problems == [f"{name}: the proposal failed: it came back nothing_fits: "
                        f"ERPClaw has no action called {name}. Nothing was changed."]


def test_check_7_passes_for_the_set_up_of_new_books(request, engine, other_database):
    args, _words = all_scenarios()[SET_UP](request, engine)
    new_books = db.make_engine(other_database)
    try:
        setup.create_own_books(new_books)  # the engine's own start: one pending company
        db.mark_demo(new_books, db.EVAL_MARK)
        assert check_refused_twice.check_scenario(new_books, SET_UP, args) == []
    finally:
        new_books.dispose()


# --- a planted write that posts again on a second approval ---------------------------------------------------------

class _Act(Input):
    text: str = "x"


def _preview(ctx, inp) -> Preview:
    sh = Shown(ctx.currency)
    sh.title("Planted twice")
    return Preview(sh.card(), "t")


def _commit_again(ctx, inp: _Act, key: str) -> Result:
    """Post, then reopen the card and drop the stored outcome, so a second approval commits again."""
    first, second = ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id, m.account.c.is_group.is_(False),
        m.account.c.account_type.not_in(("receivable", "payable"))).order_by(m.account.c.number).limit(2)).scalars()
    ledger.post(ctx, ctx.today, "journal", new_id(),
                [ledger.Line(first, debit=Decimal("1")), ledger.Line(second, credit=Decimal("1"))])
    ctx.conn.execute(update(m.approval).where(m.approval.c.id == approvals.committing(ctx))
                     .values(status="pending"))
    ctx.conn.execute(delete(m.operation_outcome).where(m.operation_outcome.c.key == key))
    return Result("Done.")


TWICE = WriteContract("post_on_second_approval", "twice1", "write", "Planted.", _Act, preview=_preview,
                      commit=_commit_again, find_by_operation_key=lambda ctx, key: None,
                      read_set=lambda ctx, inp: [], moves_money=True)


def test_check_7_names_a_write_whose_commit_posts_again_on_a_second_approval(engine, monkeypatch):
    install(monkeypatch, engine, plug("twice1", contracts=[TWICE]))
    target = Target(plugin=REGISTRY.plugins["twice1"],
                    scenarios={TWICE.name: lambda engine: ({"text": "x"}, "")}, upgrades=[], loaded_alone=False)
    problems = check_refused_twice.run(target, engine)
    assert any("approving the same card again changed" in p and "posting" in p for p in problems), problems
