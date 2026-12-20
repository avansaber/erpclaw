"""No action's operation key reaches its posted result data.

The books server passes the posted `data` to the model unchanged. The operation key is a value of the card,
so it stays out of that data whatever name it is stored under: for each action with a scenario, this test posts
it with a known operation key and asserts that the key's value appears nowhere in the posted result data, in the
stored replay copy (`operation_outcome.result_json`), on a replay (a second approve of the same card), or in what
the action's own `find_by_operation_key` returns. Made-up books only.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from unittest import mock

import pytest
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY
from conftest import IS_SQLITE_RUN

TESTS = Path(__file__).resolve().parent
SUPPLIER = "Harbor Paper Supply"
BILL_DATE = "2026-10-16"
PAY_DATE = "2026-10-20"


def _scenario_data(attribute) -> dict:
    found = {}
    for path in sorted(TESTS.glob("*/scenarios.py")):
        spec = importlib.util.spec_from_file_location(f"scenarios_{path.parent.name}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        found.update(getattr(module, attribute, {}))
    return found


SCENARIOS = {**_scenario_data("NO_MONEY_SCENARIOS"), **_scenario_data("MONEY_SCENARIOS")}


def _key_for(tag: str) -> str:
    """A key that names its tag, or for a tag too long for the 36-character key, one made from the tag's digest:
    unique to the tag either way, so a leak of it is still found."""
    key = f"key-{tag.replace('_', '-')}"
    if len(key) > 36:
        key = "key-" + hashlib.sha256(tag.encode()).hexdigest()[:32]
    assert len(key) <= 36, key
    return key


def _leak_path(obj, key: str) -> str | None:
    """Where the key's value first shows in result data, keys and values read as text, or None."""
    if isinstance(obj, dict):
        for name, value in obj.items():
            if key in str(name):
                return f"key {name!r}"
            sub = _leak_path(value, key)
            if sub is not None:
                return f"{name!r}.{sub}"
        return None
    if isinstance(obj, (list, tuple)):
        for index, value in enumerate(obj):
            sub = _leak_path(value, key)
            if sub is not None:
                return f"[{index}].{sub}"
        return None
    if key in str(obj):
        return f"value {obj!r}"
    return None


def _propose_with_known_key(engine, contract, args: dict, key: str, **kwargs):
    """Propose through the real path with the operation key set to `key` (the approval id stays random).

    `approvals._propose` draws two ids from `approvals.new_id`: the approval id, then the operation key.
    The patch below names only the second draw, and only for this one proposal.
    """
    real_new_id = approvals.new_id
    calls = []

    def fake_new_id():
        calls.append(1)
        return key if len(calls) == 2 else real_new_id()

    with mock.patch.object(approvals, "new_id", new=fake_new_id):
        card = approvals.propose(engine, contract, args, **kwargs)
    assert card.status == "card", (contract.name, card.status, card.text)
    assert card.operation_key == key, (contract.name, card.operation_key)
    assert len(calls) == 2, (contract.name, len(calls))
    return card


def _assert_key_nowhere(engine, name: str, card, out, key: str) -> None:
    assert out.status == "committed", (name, out.status, out.text)
    leak = _leak_path(out.data, key)
    assert leak is None, f"{name}: the operation key value shows in the posted data at {leak}: {out.data!r}"
    again = approvals.approve(engine, card.approval_id, card.digest)
    assert again.status == "committed", (name, again.status, again.text)
    assert again.data == out.data, (name, again.data, out.data)
    leak = _leak_path(again.data, key)
    assert leak is None, f"{name}: the operation key value shows in the replayed data at {leak}: {again.data!r}"
    with engine.connect() as conn:
        row = conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == key)).mappings().one()
        assert row["status"] == "committed", (name, row["status"])
        assert key not in row["result_json"], f"{name}: the operation key value shows in the stored copy"
        found = REGISTRY.contracts[name].find_by_operation_key(
            company_ctx(conn, company_id=row["company_id"]), key)
    assert found is not None, f"{name}: find_by_operation_key returned None for its committed key"
    assert key not in found.text, f"{name}: the operation key value shows in the read-back text"
    leak = _leak_path(found.data, key)
    assert leak is None, f"{name}: the operation key value shows in the read-back data at {leak}: {found.data!r}"


def _run(engine, name: str, args: dict):
    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return card, out


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_operation_key_reaches_no_posted_result_data(request, engine, name):
    if IS_SQLITE_RUN and name in ("add_person", "change_person", "remove_person"):
        # People-change proposals refuse on file books (one person); their keys are PostgreSQL-only setup.
        pytest.skip(f"people-change scenario on file books: {name}")
    args, words = SCENARIOS[name](request, engine)
    contract = REGISTRY.contracts[name]
    key = _key_for(name)
    if name == "set_up_company":
        with engine.connect() as conn:
            company = conn.execute(select(m.company.c.id).where(m.company.c.status == "pending")).scalar_one()
        card = _propose_with_known_key(engine, contract, args, key, company_id=company,
                                       owner_words=words or None)
    else:
        card = _propose_with_known_key(engine, contract, args, key, owner_words=words or None)
    out = approvals.approve(engine, card.approval_id, card.digest)
    _assert_key_nowhere(engine, name, card, out, key)


def _no_network(tmp_path, monkeypatch) -> None:
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))


def _bill(engine, foreign: bool) -> None:
    _run(engine, "add_supplier", {"name": SUPPLIER})
    if foreign:
        _run(engine, "set_exchange_rate", {"currency": "EUR", "rate": "1.085", "date": BILL_DATE})
    fields = {"supplier": SUPPLIER, "date": BILL_DATE,
              "lines": [{"account": "Electricity", "amount": "800.00" if foreign else "250.00"}]}
    if foreign:
        fields["currency"] = "EUR"
    _run(engine, "record_bill", fields)


def _pay_fields(foreign: bool) -> dict:
    fields = {"supplier": SUPPLIER, "amount": "800.00" if foreign else "250.00"}
    if foreign:
        fields.update({"currency": "EUR", "rate": "1.09", "date": PAY_DATE})
    return fields


def test_pay_supplier_home_holds_no_operation_key(engine):
    _bill(engine, foreign=False)
    key = _key_for("pay_supplier_home")
    card = _propose_with_known_key(engine, REGISTRY.contracts["pay_supplier"], _pay_fields(False), key)
    out = approvals.approve(engine, card.approval_id, card.digest)
    _assert_key_nowhere(engine, "pay_supplier", card, out, key)


def test_pay_supplier_foreign_holds_no_operation_key(engine, tmp_path, monkeypatch):
    _no_network(tmp_path, monkeypatch)
    _bill(engine, foreign=True)
    key = _key_for("pay_supplier_foreign")
    card = _propose_with_known_key(engine, REGISTRY.contracts["pay_supplier"], _pay_fields(True), key)
    out = approvals.approve(engine, card.approval_id, card.digest)
    _assert_key_nowhere(engine, "pay_supplier", card, out, key)


def test_reverse_supplier_payment_home_holds_no_operation_key(engine):
    _bill(engine, foreign=False)
    _, paid = _run(engine, "pay_supplier", _pay_fields(False))
    key = _key_for("rev_supplier_pay_home")
    card = _propose_with_known_key(engine, REGISTRY.contracts["reverse_supplier_payment"],
                                   {"payment": paid.data["number"]}, key)
    out = approvals.approve(engine, card.approval_id, card.digest)
    _assert_key_nowhere(engine, "reverse_supplier_payment", card, out, key)


def test_reverse_supplier_payment_foreign_holds_no_operation_key(engine, tmp_path, monkeypatch):
    _no_network(tmp_path, monkeypatch)
    _bill(engine, foreign=True)
    _, paid = _run(engine, "pay_supplier", _pay_fields(True))
    key = _key_for("rev_supplier_pay_foreign")
    card = _propose_with_known_key(engine, REGISTRY.contracts["reverse_supplier_payment"],
                                   {"payment": paid.data["number"]}, key)
    out = approvals.approve(engine, card.approval_id, card.digest)
    _assert_key_nowhere(engine, "reverse_supplier_payment", card, out, key)
