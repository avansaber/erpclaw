"""A planted plugin whose cards post opening balances through core's service and make an opening bill through the
purchases service. Nothing here ships: it is registered for one test and installed only into the test books."""
from __future__ import annotations

import hashlib
import json

from pydantic import Field

import service_plugins as sp  # tests/ is on the path (pytest rootdir)
from erpclaw_core import ledger
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Card, Input, Preview, Result, WriteContract
from erpclaw_core.plugins import Plugin, call_service

NAME = "balances_caller"
USES = ["core.preview_opening_balances?", "core.make_opening_balances?",
        "purchases.preview_make_bill?", "purchases.make_bill?"]


class TestBalancesLine(Input):
    account: str = Field(description="Account number.")
    debit: str | None = Field(default=None, description="Debit amount.")
    credit: str | None = Field(default=None, description="Credit amount.")


class RecordTestBalances(Input):
    lines: list[TestBalancesLine] = Field(description="Balances.")
    source_label: str = Field(default="test file", description="Label.")


def _money(ctx: Ctx, value: str | None) -> dict | None:
    return None if value is None else {"value": value, "currency": ctx.currency}


def balances_input(ctx: Ctx, rows: list[tuple[str, str | None, str | None]], label: str = "test file") -> dict:
    """The service's input for (account number, debit, credit) rows."""
    return {"lines": [{"account_id": ledger.account_by_number(ctx, number)["id"], "debit": _money(ctx, debit),
                       "credit": _money(ctx, credit)} for number, debit, credit in rows],
            "source_label": label}


def _balances_input(ctx: Ctx, inp: RecordTestBalances) -> dict:
    return balances_input(ctx, [(row.account, row.debit, row.credit) for row in inp.lines], inp.source_label)


def _card(title: str, out: dict) -> Preview:
    rows = [(row["label"], row["value"]) for row in out["card_rows"]]
    books = [f"{ln['account_number']} {ln['account_name']} {ln['debit']} {ln['credit']}" for ln in out["lines"]]
    token = hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()
    return Preview(Card(title, rows, books), token)


def preview_balances(ctx: Ctx, inp: RecordTestBalances) -> Preview:
    out = call_service(ctx, NAME, "core.preview_opening_balances", _balances_input(ctx, inp))
    return _card("Record test balances", out)


def read_set_balances(ctx: Ctx, inp: RecordTestBalances) -> list[tuple[str, str]]:
    out = call_service(ctx, NAME, "core.preview_opening_balances", _balances_input(ctx, inp))
    return [(table, key) for table, key in out["read_set"]]


def commit_balances(ctx: Ctx, inp: RecordTestBalances, key: str) -> Result:
    out = call_service(ctx, NAME, "core.make_opening_balances", _balances_input(ctx, inp))
    return Result(f"Recorded test balances {out['number']}.",
                  {"number": out["number"], "voucher_id": out["voucher_id"], "lines": out["lines"]})


class TestOpeningBill(Input):
    supplier_id: str = Field(max_length=36)
    amount: str = Field(max_length=20)
    original_date: str = Field(max_length=10)
    old_number: str = Field(max_length=40)


def _bill_input(inp: TestOpeningBill) -> dict:
    return {"supplier_id": inp.supplier_id, "lines": [{"amount": inp.amount}],
            "opening": {"original_date": inp.original_date, "old_number": inp.old_number}}


def preview_bill(ctx: Ctx, inp: TestOpeningBill) -> Preview:
    return _card("Make a test opening bill", call_service(ctx, NAME, "purchases.preview_make_bill", _bill_input(inp)))


def read_set_bill(ctx: Ctx, inp: TestOpeningBill) -> list[tuple[str, str]]:
    out = call_service(ctx, NAME, "purchases.preview_make_bill", _bill_input(inp))
    return [(table, key) for table, key in out["read_set"]]


def commit_bill(ctx: Ctx, inp: TestOpeningBill, key: str) -> Result:
    out = call_service(ctx, NAME, "purchases.make_bill", _bill_input(inp))
    return Result("Made a test opening bill.", {"bill": out})


CONTRACTS = [
    WriteContract("record_test_balances", NAME, "write", "Record test balances through core's service.",
                  RecordTestBalances, preview=preview_balances, commit=commit_balances,
                  read_set=read_set_balances, find_by_operation_key=lambda ctx, key: None,
                  moves_money=True, plain="record test balances"),
    WriteContract("make_test_opening_bill", NAME, "write", "Make an opening bill through the purchases service.",
                  TestOpeningBill, preview=preview_bill, commit=commit_bill,
                  read_set=read_set_bill, find_by_operation_key=lambda ctx, key: None,
                  moves_money=True, plain="make a test opening bill"),
]


def plugin() -> Plugin:
    return Plugin(manifest=sp.manifest(NAME, uses=list(USES), contracts={c.name: c.effect for c in CONTRACTS}),
                  kind="business-module", contracts=list(CONTRACTS), artifact_digest="0" * 64)


def install(monkeypatch, engine) -> None:
    """This caller, validated with the loaded set (core declares and registers its two services) and installed into
    the test books."""
    sp.install(monkeypatch, engine, plugin())
