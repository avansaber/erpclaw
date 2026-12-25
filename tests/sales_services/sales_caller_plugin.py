"""A planted caller for the sales payment services tests: another plugin whose own card previews and writes
customer payments and refunds through the sales services. Nothing here ships: it is registered for one test and
installed only into the test books."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Literal

from pydantic import Field

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Card, Input, Preview, Result, WriteContract
from erpclaw_core.plugins import call_service

CALLER = "svc_caller"


class PayItem(Input):
    customer_id: str = Field(max_length=36)
    amount: str = Field(max_length=20)
    currency: str = Field(min_length=3, max_length=3)
    date: dt.date
    account_id: str = Field(max_length=36)
    mode: Literal["invoice", "oldest_first", "on_account"]
    invoice: str | None = Field(default=None, max_length=30)
    method: str | None = Field(default=None, max_length=60)
    reference: str | None = Field(default=None, max_length=140)


class CollectIn(Input):
    items: list[PayItem] = Field(min_length=1)


class RefundItem(Input):
    payment: str = Field(max_length=30)
    amount: str = Field(max_length=20)
    currency: str = Field(min_length=3, max_length=3)
    date: dt.date
    account_id: str = Field(max_length=36)
    method: str | None = Field(default=None, max_length=60)
    reference: str | None = Field(default=None, max_length=140)
    invoice: str | None = Field(default=None, max_length=30)


class RepayIn(Input):
    items: list[RefundItem] = Field(min_length=1)


def _pay_input(item: PayItem) -> dict:
    out = {"customer_id": item.customer_id, "amount": {"value": item.amount, "currency": item.currency},
           "date": item.date.isoformat(), "account_id": item.account_id, "mode": item.mode}
    if item.invoice is not None:
        out["invoice"] = item.invoice
    if item.method is not None:
        out["method"] = item.method
    if item.reference is not None:
        out["reference"] = item.reference
    return out


def _refund_input(item: RefundItem) -> dict:
    out = {"payment": item.payment, "amount": {"value": item.amount, "currency": item.currency},
           "date": item.date.isoformat(), "account_id": item.account_id}
    if item.method is not None:
        out["method"] = item.method
    if item.reference is not None:
        out["reference"] = item.reference
    if item.invoice is not None:
        out["invoice"] = item.invoice
    return out


def _token(*parts) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def _preview_collect(ctx: Ctx, inp: CollectIn) -> list[dict]:
    return [call_service(ctx, CALLER, "sales.preview_customer_payment", _pay_input(item))
            for item in inp.items]


def preview_collect(ctx: Ctx, inp: CollectIn) -> Preview:
    """The caller's card, showing each service preview: what each payment applies and leaves as credit."""
    shown = _preview_collect(ctx, inp)
    lines = []
    for pos, out in enumerate(shown, 1):
        applied = ", ".join(f"{a['number']} {a['amount']}" for a in out["allocations"]) or "no invoice"
        lines.append((f"Payment {pos}", f"{applied}; credit {out['unallocated']}"))
    books = [f"{ln['account_number']} {ln['account_name']} debit {ln['debit']} credit {ln['credit']}"
             for out in shown for ln in out["lines"]]
    return Preview(Card("Collect through the caller", lines, books),
                   _token(json.dumps(shown, sort_keys=True)))


def read_set_collect(ctx: Ctx, inp: CollectIn) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for out in _preview_collect(ctx, inp):
        rows.extend(tuple(r) for r in out["read_set"])
    return rows


def commit_collect(ctx: Ctx, inp: CollectIn, key: str) -> Result:
    """One card, any number of payments: each writes through the sales service."""
    made = [call_service(ctx, CALLER, "sales.make_customer_payment", _pay_input(item)) for item in inp.items]
    numbers = ", ".join(m["number"] for m in made)
    return Result(f"Collected {len(made)} payment(s): {numbers}.",
                  {"payments": [{"number": m["number"], "payment_id": m["payment_id"],
                                 "allocations": m["allocations"], "unallocated": m["unallocated"]}
                                for m in made]})


def _preview_repay(ctx: Ctx, inp: RepayIn) -> list[dict]:
    return [call_service(ctx, CALLER, "sales.preview_customer_refund", _refund_input(item))
            for item in inp.items]


def preview_repay(ctx: Ctx, inp: RepayIn) -> Preview:
    """The caller's card, showing each service preview: from the payment's credit, or off its invoice."""
    shown = _preview_repay(ctx, inp)
    lines = []
    for pos, out in enumerate(shown, 1):
        if out["path"] == "credit":
            lines.append((f"Refund {pos}", "from the payment's credit"))
        else:
            lines.append((f"Refund {pos}", f"off {out.get('invoice')}, now {out.get('status_after')}"))
    books = [f"{ln['account_number']} {ln['account_name']} debit {ln['debit']} credit {ln['credit']}"
             for out in shown for ln in out["lines"]]
    return Preview(Card("Repay through the caller", lines, books),
                   _token(json.dumps(shown, sort_keys=True)))


def read_set_repay(ctx: Ctx, inp: RepayIn) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for out in _preview_repay(ctx, inp):
        rows.extend(tuple(r) for r in out["read_set"])
    return rows


def commit_repay(ctx: Ctx, inp: RepayIn, key: str) -> Result:
    made = [call_service(ctx, CALLER, "sales.make_customer_refund", _refund_input(item)) for item in inp.items]
    return Result(f"Repaid {len(made)} refund(s).",
                  {"refunds": [{k: m[k] for k in ("refund_number", "reversed", "new_payment",
                                                                  "invoice", "owes_after", "invoice_status") if k in m}
                               for m in made]})


def _by_key(ctx: Ctx, key: str) -> Result | None:
    return None


COLLECT = WriteContract("caller_collect", CALLER, "write",
                        "Collect customer payments through the sales service.", CollectIn,
                        preview=preview_collect, commit=commit_collect,
                        find_by_operation_key=_by_key, read_set=read_set_collect,
                        moves_money=True)
REPAY = WriteContract("caller_repay", CALLER, "write",
                      "Repay customer refunds through the sales service.", RepayIn,
                      preview=preview_repay, commit=commit_repay,
                      find_by_operation_key=_by_key, read_set=read_set_repay,
                      moves_money=True)


def caller_plugin():
    """The planted plugin, declaring the four sales services."""
    from test_plugins import plug  # tests/ is on the path

    return plug(CALLER, contracts=[COLLECT, REPAY],
                declare={"depends": {"sales": ">=0.0.1"},
                         "uses": ["sales.preview_customer_payment", "sales.make_customer_payment",
                                  "sales.preview_customer_refund", "sales.make_customer_refund"]})
