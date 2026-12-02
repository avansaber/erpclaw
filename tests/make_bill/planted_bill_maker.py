"""A planted plugin that makes supplier bills through the purchases services, inside its own approved card, and
answers before a bill it made is cancelled. Nothing here ships: it is registered for one test and installed only
into the test books."""
from __future__ import annotations

import hashlib
import json

from pydantic import Field

from erpclaw_core import payables
from erpclaw_core.common import Ctx, new_id
from erpclaw_core.contracts import Card, Contract, Input, Preview, Result, Service, ServiceModel
from erpclaw_core.manifest import ServiceDecl
from erpclaw_core.plugins import Plugin, call_service

import service_plugins as sp  # tests/ is on the path (pytest rootdir)

NAME = "bill_maker"
TITLE = "Bill Maker"
USES = ["purchases.preview_make_bill", "purchases.make_bill", "purchases.bill_state"]
# what the maker answers before a cancel; a test sets it
ANSWER = {"allow": True, "text": ""}
ASKED: list[dict] = []


class MakeBills(Input):
    bills: list[dict] = Field(min_length=1, max_length=5)


class OpenItself(Input):
    supplier_id: str = Field(max_length=36)


def _previews(ctx: Ctx, inp: MakeBills) -> list[dict]:
    return [call_service(ctx, NAME, "purchases.preview_make_bill", bill) for bill in inp.bills]


def preview_make(ctx: Ctx, inp: MakeBills) -> Preview:
    outs = _previews(ctx, inp)
    rows = []
    for out in outs:
        rows += [(row["label"], row["value"]) for row in out["card_rows"]]
    books = [f"{ln['account_number']} {ln['account_name']} {ln['debit']} {ln['credit']} {ln['party']}".strip()
             for out in outs for ln in out["lines"]]
    token = hashlib.sha256(json.dumps(outs, sort_keys=True).encode()).hexdigest()
    return Preview(Card("Make bills", rows, books), token)


def read_set_make(ctx: Ctx, inp: MakeBills) -> list[tuple[str, str]]:
    return sorted({(table, key) for out in _previews(ctx, inp) for table, key in out["read_set"]})


def commit_make(ctx: Ctx, inp: MakeBills, key: str) -> Result:
    made = [call_service(ctx, NAME, "purchases.make_bill", bill) for bill in inp.bills]
    return Result(f"Made {len(made)} bills.", {"bills": made})


def preview_open(ctx: Ctx, inp: OpenItself) -> Preview:
    return Preview(Card("Open an item", [("Supplier", inp.supplier_id)], []), inp.supplier_id)


def commit_open(ctx: Ctx, inp: OpenItself, key: str) -> Result:
    """Opens a supplier's item itself, with no purchases service between: never allowed."""
    payables.open_item(ctx, supplier_id=inp.supplier_id, source_type="supplier_bill", source_id=new_id(),
                       source_number="PLANTED-1", posting_date=ctx.today, amount="10.00")
    return Result("Opened.")


class CheckIn(ServiceModel):
    kind: str
    document_id: str
    number: str


class CheckOut(ServiceModel):
    allow: bool
    text: str


def cancel_check(ctx: Ctx, inp: CheckIn) -> dict:
    ASKED.append(inp.model_dump())
    return dict(ANSWER)


CONTRACTS = [
    Contract("maker_make_bills", NAME, "write", "Make supplier bills through the purchases services.", MakeBills,
             preview=preview_make, commit=commit_make, find_by_operation_key=lambda ctx, key: None,
             read_set=read_set_make),
    Contract("maker_open_item", NAME, "write", "Open a supplier's item itself.", OpenItself,
             preview=preview_open, commit=commit_open, find_by_operation_key=lambda ctx, key: None,
             read_set=lambda ctx, inp: [("company", ctx.company_id)]),
]
SERVICES = [Service("cancel_check", "read", CheckIn, CheckOut, cancel_check)]


def plugin(**over) -> Plugin:
    fields = dict(depends={"purchases": ">=0.0.1"}, uses=list(USES),
                  contracts={c.name: c.effect for c in CONTRACTS},
                  services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
                  cancel_check="cancel_check")
    fields.update(over)
    made = Plugin(manifest=sp.manifest(NAME, **fields), kind="business-module", contracts=list(CONTRACTS),
                  services=list(SERVICES), artifact_digest="0" * 64)
    made.title = TITLE
    return made
