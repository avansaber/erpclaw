"""No posted result data holds an operation key.

The books server passes the posted `data` to the model unchanged. The operation
key is a value of the card, so it stays out of that data: for every action, in
the home currency, in a foreign currency, and on a replay (a second approve of
the same card, and the contract's own read-back, also for an outcome stored
before the fix). Made-up books only.

The first test reads the source of `packages/` and `plugins/` and fails when a
`Result(...)` data dict names `"operation_key"` (a check of the code, not of
the owner's words, so rule 6 allows it). The door tests post and replay
`reverse_supplier_payment` and `pay_supplier`, in the home currency and in a
foreign currency, and find no key named `operation_key` at any depth of the
result data.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core import supplier_payment_reversals as reversals
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY

TODAY = "2026-11-15"
SUPPLIER = "Harbor Paper Supply"
BILL_DATE = "2026-11-05"


def _result_data_hits(path: Path) -> list[tuple[str, int]]:
    """Every `Result(...)` in one file whose data holds `"operation_key"`."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError:
        return []
    hits: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        is_result = (isinstance(func, ast.Name) and func.id == "Result") or (
            isinstance(func, ast.Attribute) and func.attr == "Result"
        )
        if not is_result:
            continue
        data_node: ast.AST | None = None
        for kw in node.keywords:
            if kw.arg == "data":
                data_node = kw.value
                break
        if data_node is None and len(node.args) >= 2:
            data_node = node.args[1]
        if data_node is None:
            continue
        for sub in ast.walk(data_node):
            if isinstance(sub, ast.Constant) and sub.value == "operation_key":
                hits.append((str(path), node.lineno))
                break
            if isinstance(sub, ast.keyword) and sub.arg == "operation_key":
                hits.append((str(path), node.lineno))
                break
    return hits


def test_no_posted_result_data_names_operation_key():
    root = Path(__file__).resolve().parents[2]
    hits: list[tuple[str, int]] = []
    for base in ("packages", "plugins"):
        top = root / base
        if not top.is_dir():
            continue
        for path in sorted(top.rglob("*.py")):
            hits.extend(_result_data_hits(path))
    assert hits == [], f"Result data names operation_key: {hits}"


@pytest.fixture
def books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        for action, fields in (
                ("set_up_company", {"name": "Key Test Co", "currency": "USD", "fiscal_year_start_month": 1,
                                    "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"}),
                ("add_supplier", {"name": SUPPLIER}),
                ("set_exchange_rate", {"currency": "EUR", "rate": "1.085", "date": BILL_DATE})):
            _posted(eng, owner, action, fields)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _posted(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _key_of(eng, card_id):
    with eng.connect() as conn:
        return conn.execute(select(m.approval.c.operation_key).where(m.approval.c.id == card_id)).scalar_one()


def _holds_no_key_at_any_depth(data, key):
    assert isinstance(data, dict) and data, data

    def walk(obj):
        if isinstance(obj, dict):
            assert "operation_key" not in obj, data
            for value in obj.values():
                walk(value)
        elif isinstance(obj, (list, tuple)):
            for value in obj:
                walk(value)

    walk(data)
    assert "operation_key" not in json.dumps(data), data
    assert key not in json.dumps(data), data


def _check_posted_and_replays(eng, owner, action, fields):
    card, posted = _posted(eng, owner, action, fields)
    key = _key_of(eng, card["card_id"])
    assert key
    # the first answer: what the books server hands to the model as the posted data
    _holds_no_key_at_any_depth(posted["data"], key)
    # a replay: the same card approved again reads its stored outcome back
    again = door.approve(eng, card["card_id"], card["digest"], owner)
    assert again["kind"] == "posted", again
    assert again["data"] == posted["data"]
    _holds_no_key_at_any_depth(again["data"], key)
    # a replay through the contract's own read-back
    with eng.connect() as conn:
        found = REGISTRY.contracts[action].find_by_operation_key(company_ctx(conn), key)
    assert found is not None and found.text == posted["text"]
    assert found.data == posted["data"]
    _holds_no_key_at_any_depth(found.data, key)
    return posted


def _pay_then_reverse_and_check(eng, owner, bill_fields, pay_fields):
    _posted(eng, owner, "record_bill", {"supplier": SUPPLIER, "date": BILL_DATE, **bill_fields})
    paid = _check_posted_and_replays(eng, owner, "pay_supplier", {"supplier": SUPPLIER, **pay_fields})
    assert paid["data"]["number"].startswith("SPAY-")
    undone = _check_posted_and_replays(eng, owner, "reverse_supplier_payment",
                                       {"payment": paid["data"]["number"]})
    assert undone["data"]["number"] == paid["data"]["number"]
    return paid, undone


def test_home_currency_payment_and_reversal_hold_no_operation_key(books):
    eng, owner = books
    paid, undone = _pay_then_reverse_and_check(
        eng, owner,
        {"lines": [{"account": "Electricity", "amount": "250.00"}]},
        {"amount": "250.00"})
    assert set(paid["data"]) == {"id", "number", "posting_id", "supplier_id"}
    assert set(undone["data"]) == {"id", "number", "posting_id"}


def test_foreign_currency_payment_and_reversal_hold_no_operation_key(books):
    eng, owner = books
    paid, undone = _pay_then_reverse_and_check(
        eng, owner,
        {"lines": [{"account": "Electricity", "amount": "800.00"}], "currency": "EUR"},
        {"amount": "800.00", "currency": "EUR", "rate": "1.09", "date": "2026-11-10"})
    assert set(paid["data"]) == {"id", "number", "posting_id", "supplier_id", "currency", "rate"}
    assert (paid["data"]["currency"], paid["data"]["rate"]) == ("EUR", "1.09")
    assert set(undone["data"]) == {"id", "number", "posting_id"}


class _Stored:
    """One committed reverse_supplier_payment outcome, as a SELECT of `find_reversal_by_key` reads it."""

    def __init__(self, payload):
        self.payload = payload

    def execute(self, statement):
        assert statement.is_select
        return SimpleNamespace(scalar_one_or_none=lambda: json.dumps(self.payload))


def test_replay_of_a_reversal_outcome_stored_before_the_fix_drops_the_key():
    stored = {"text": "Reversed SPAY-2026-00001 (250.00 USD) on 2026-11-15: "
                      "BILL-2026-00001 is owed 250.00 again. The original entries are kept.",
              "data": {"id": "payment", "number": "SPAY-2026-00001", "posting_id": "posting",
                       "operation_key": "old-card-key"},
              "figures": ["250.00", "250.00"],
              "amounts": [{"what": "amount", "of": "SPAY-2026-00001", "value": "250.00", "currency": "USD"}]}
    conn = _Stored(stored)
    found = reversals.find_reversal_by_key(SimpleNamespace(conn=conn, company_id="co"), "old-card-key")
    assert found.text == stored["text"] and found.figures == stored["figures"]
    assert found.data == {"id": "payment", "number": "SPAY-2026-00001", "posting_id": "posting"}
    _holds_no_key_at_any_depth(found.data, "old-card-key")
