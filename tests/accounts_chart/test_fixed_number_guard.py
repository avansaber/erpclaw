"""Every account number the code finds or checks by number is in one constant, and such an account keeps working
after another account is merged into it."""
from __future__ import annotations

import io
import re
import tokenize
from datetime import date
from pathlib import Path

from sqlalchemy import select, update

from erpclaw_core import accounts, door, ledger, profit
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.periods import Period

ROOT = Path(__file__).resolve().parents[2]
NUMBER = re.compile(r"[1-9][0-9]{3}")
# Product files that hold account numbers as data, not as a lookup: the constant itself, the seed chart, the
# US chart data, and the schema history.
SKIPPED = ("packages/erpclaw-core/src/erpclaw_core/accounts.py", "packages/erpclaw-core/src/erpclaw_core/setup.py")
SKIPPED_PARTS = ("/migrations/", "/erpclaw_usa/data/")
# (file, number) pairs a reader may still name outside the constant, each with its reason. None today: the
# year-end stock check sums every stock-role leaf, and example texts such as "e.g. 1100 Bank" are not a bare
# number, so they never match.
ALLOWED: set[tuple[str, str]] = set()


def scan(paths) -> list[tuple[str, int, str]]:
    """Each quoted account number in the code, as (file, line, number), that is neither fixed nor allowed."""
    found = []
    for path in paths:
        rel = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.as_posix()
        if rel in SKIPPED or any(part in f"/{rel}" for part in SKIPPED_PARTS):
            continue
        for tok in tokenize.generate_tokens(io.StringIO(path.read_text()).readline):
            if tok.type != tokenize.STRING:
                continue
            body = tok.string.strip("rbuRBU").strip("\"'")
            if NUMBER.fullmatch(body) and body not in accounts.FIXED_NUMBERS and (rel, body) not in ALLOWED:
                found.append((rel, tok.start[0], body))
    return found


def _product_files():
    return sorted(p for pattern in ("packages/*/src/**/*.py", "plugins/*/src/**/*.py") for p in ROOT.glob(pattern))


def _done(engine, action, fields) -> dict:
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def _profit(engine):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        result = profit.run(ctx, Period(date(2026, 1, 1), date(2026, 12, 31), "2026"), None, None)
    return {row.label: row.value for row in result.rows}


def test_every_fixed_number_is_in_the_constant(engine):
    assert sorted(accounts.FIXED_NUMBERS) == ["1000", "1195", "1196", "1200", "2000", "4100", "4120", "4130",
                                              "5100", "6000", "6310", "6320", "6810", "6820", "6830", "6900"]
    assert set(accounts.SPECIAL_LEAVES) <= set(accounts.FIXED_NUMBERS)
    assert scan(_product_files()) == []

    # 4135 holds sales returns too (books brought in with two returns accounts); merged into 4130, its lines
    # stay in profit.
    _done(engine, "add_account", {"name": "Old returns", "parent": "4000", "number": "4135"})
    _done(engine, "add_account", {"name": "Promotions", "parent": "4000", "number": "4125"})
    _done(engine, "record_journal", {"date": "2026-10-20", "lines": [
        {"account": "4135", "debit": "40.00"}, {"account": "4125", "debit": "10.00"},
        {"account": "1100", "credit": "50.00"}]})
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        conn.execute(update(m.account).where(m.account.c.company_id == ctx.company_id,
                                            m.account.c.number == "4135").values(
            account_type="sales_returns", normal_side="debit"))
    before = _profit(engine)
    _done(engine, "merge_accounts", {"source": "4135", "target": "4130"})
    _done(engine, "merge_accounts", {"source": "4125", "target": "4120"})
    after = _profit(engine)
    assert after["Sales"] == before["Sales"] - 50
    assert after["Cost of goods sold"] == before["Cost of goods sold"]
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        for number in accounts.FIXED_NUMBERS:
            if conn.execute(select(m.account.c.id).where(m.account.c.company_id == ctx.company_id,
                                                         m.account.c.number == number)).first() is None:
                continue  # the payments accounts exist once a provider is set up
            row = ledger.account_by_number(ctx, number)
            assert not row["frozen"] and row["merged_into_id"] is None, number


def test_a_planted_literal_fails_the_guard(tmp_path):
    planted = tmp_path / "planted.py"
    planted.write_text('from erpclaw_core import ledger\n\n\ndef bank(ctx):\n'
                       '    return ledger.account_by_number(ctx, "1150")\n')
    assert scan([planted]) == [(planted.as_posix(), 5, "1150")]
    fixed = tmp_path / "fixed.py"
    fixed.write_text('def sales(ctx, ledger):\n    return ledger.account_by_number(ctx, "4100")\n')
    assert scan([fixed]) == []
