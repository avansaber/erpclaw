"""The kit and work-order cards use core's day, token hash and stored result; each gives the same bytes."""
from __future__ import annotations

import ast
import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.contracts import Amount, Result, Shown, state_token
from erpclaw_core.dates import display_day
from erpclaw_core.outcomes import committed_result
from erpclaw_manufacturing.contracts import kit

from work_order_books import MAIN, Shop

CONTRACTS = Path(kit.__file__).parent


def test_the_kit_and_work_order_cards_hold_no_copy_of_a_core_helper():
    for name in ("kit.py", "work_order.py"):
        tree = ast.parse((CONTRACTS / name).read_text(encoding="utf-8"))
        assert not {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)} & {
            "_day", "_committed"}, name
        imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        assert "hashlib" not in imported, name


def test_core_shows_a_day_as_the_cards_did():
    for n in range(366 + 365):
        day = date(2027, 1, 1) + timedelta(days=n)
        assert display_day(day) == f"{day.day} {day:%b %Y}"


def test_a_card_token_keeps_its_bytes():
    sh = Shown("USD")
    sh.title("Build kits")
    sh.line("Kit", 'Café "set" | 2')
    sh.book("Nothing posts.")
    card = sh.card()
    rows = [("item", "b"), ("company", "a")]
    text = json.dumps({"card": card.as_dict(), "rows": sorted(rows)}, sort_keys=True, default=str)
    expected = hashlib.sha256(text.encode()).hexdigest()
    assert state_token(text) == expected
    assert kit._token(card, rows) == expected


def test_core_reads_a_committed_result_as_stored(engine):
    shop = Shop(engine, "Part")
    shop.stock_item("Widget")
    shop.received("Part", "2", "10.00")
    shop.play("mfg_bom_save", finished_item="Widget", warehouse=MAIN, lines=[{"component": "Part", "qty": "1"}])
    shop.play("build_kit", item="Widget", quantity="1")
    number = shop.released("Widget", "1")
    shop.play("complete_work_order", order=number, good="1")
    outcome, approval = m.operation_outcome, m.approval
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=shop.company)
        rows = conn.execute(select(outcome.c.key, outcome.c.result_json, approval.c.contract).join(
            approval, approval.c.id == outcome.c.approval_id).where(
            outcome.c.company_id == shop.company, outcome.c.status == "committed",
            approval.c.contract.in_(["build_kit", "complete_work_order"]))).all()
        assert sorted(row.contract for row in rows) == ["build_kit", "complete_work_order"]
        for key, raw, contract in rows:
            stored = json.loads(raw)
            expected = Result(stored["text"], stored.get("data", {}), stored.get("figures", []),
                              [Amount(**a) for a in stored.get("amounts", [])])
            assert expected.amounts
            assert committed_result(ctx, key, contract=contract) == expected
            assert committed_result(ctx, key, contract="close_work_order") is None
