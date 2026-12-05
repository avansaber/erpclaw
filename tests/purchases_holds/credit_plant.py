"""A test-only purchases card that posts a supplier credit voucher and lowers one bill's item through the
core payables, standing in for the supplier credit card. Registered on the purchases plugin for one test
only; nothing here ships."""
from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger, payables
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.money import to_decimal
from erpclaw_core.plugins import REGISTRY
from erpclaw_purchases import submit
from erpclaw_purchases import tables as t

NAME = "plant_supplier_credit"


class PlantCreditInput(Input):
    bill: str = Field(max_length=30, description="The bill number the credit lowers.")
    amount: str = Field(max_length=20, description="The credit applied to the bill, as exact decimal text.")
    post: bool = Field(default=True, description="False leaves the voucher out and only lowers the item.")
    credit_total: str | None = Field(
        default=None, max_length=20,
        description="The voucher's total, when the credit is larger than what the bill takes.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """The planted credit posts on today, so it takes no date."""
        return True


def _item(ctx: Ctx, bill: dict) -> dict:
    from erpclaw_core.payable_tables import supplier_payable

    row = ctx.conn.execute(select(supplier_payable).where(
        supplier_payable.c.company_id == ctx.company_id,
        supplier_payable.c.supplier_id == bill["supplier_id"],
        supplier_payable.c.source_type == "supplier_bill",
        supplier_payable.c.source_id == bill["id"])).mappings().first()
    if row is None:
        raise Refusal("Nothing is owed to a supplier for that document.", "no_payable")
    return dict(row)


def preview_plant(ctx: Ctx, inp: PlantCreditInput) -> Preview:
    bill = submit.find_bill(ctx, inp.bill, ("submitted",))
    item = _item(ctx, bill)
    sh = Shown(ctx.currency)
    sh.line("Bill", bill["number"])
    sh.line("Owes", sh.amount(item["outstanding"]))
    sh.line("Credit", sh.amount(to_decimal(inp.amount)))
    sh.book("A planted supplier credit for the tests.")
    sh.title("Plant a supplier credit")
    return Preview(sh.card(), "plant-supplier-credit-v1")


def read_set_plant(ctx: Ctx, inp: PlantCreditInput) -> list:
    bill = submit.find_bill(ctx, inp.bill, ("submitted",))
    item = _item(ctx, bill)
    return sorted({("company", ctx.company_id), ("purchase_bill", bill["id"]),
                   ("supplier_payable", item["id"])})


def commit_plant(ctx: Ctx, inp: PlantCreditInput, key: str) -> Result:
    bill = submit.find_bill(ctx, inp.bill, ("submitted",))
    item = _item(ctx, bill)
    total = to_decimal(inp.credit_total) if inp.credit_total is not None else to_decimal(inp.amount)
    if inp.post:
        payable = payables.payable_account(ctx)
        clearing = ledger.account_by_number(ctx, "2300")
        ledger.post(ctx, ctx.today, "supplier_credit", key,
                    [ledger.Line(payable["id"], debit=total, party_id=bill["supplier_id"]),
                     ledger.Line(clearing["id"], credit=total)], operation_key=key)
    done = payables.apply_credit(ctx, item_id=item["id"], amount=to_decimal(inp.amount),
                                 source_type="supplier_credit", source_id=key)
    sh = Shown(ctx.currency)
    out = sh.amount(done["outstanding"], "outstanding", bill["number"])
    return Result(f"Planted a credit of {inp.amount} on {bill['number']}; {out} {ctx.currency} still owed.",
                  {"number": bill["number"]}, [out], sh.amounts)


def plant_by_key(ctx: Ctx, key: str) -> Result | None:
    return None


CONTRACT = WriteContract(
    NAME, "purchases", "write", "Plant a supplier credit for the tests.", PlantCreditInput,
    preview=preview_plant, commit=commit_plant, read_set=read_set_plant,
    find_by_operation_key=plant_by_key, amounts=("outstanding",), moves_money=True,
    no_date_reason={"en": "the planted credit posts on today."})

# The loader wraps each contract's callbacks as it registers them; the planted card is registered by hand, so it
# is wrapped here, the same way, or its commit runs with no approval scope.
from erpclaw_core import approval_scope as _scope

for _callback in ("preview", "commit", "read_set", "find_by_operation_key"):
    _fn = getattr(CONTRACT, _callback)
    if _fn is not None:
        setattr(CONTRACT, _callback, _scope._wrap_contract(_fn, "purchases", NAME, _callback))


@pytest.fixture
def planted_credit(monkeypatch):
    """The planted credit card on the purchases plugin, removed after the test."""
    plugin = REGISTRY.plugins["purchases"]
    monkeypatch.setattr(plugin, "contracts", [*plugin.contracts, CONTRACT])
    monkeypatch.setitem(REGISTRY.contracts, NAME, CONTRACT)
    monkeypatch.setitem(REGISTRY.contract_plugin, NAME, "purchases")
    monkeypatch.setitem(plugin.manifest.contracts, NAME, "write")
    return CONTRACT
