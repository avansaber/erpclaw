"""A planted caller for the open purchase order tests: a plugin other than move-in that declares the purchases
import services and calls the write in its own card's commit. Nothing here ships: it is registered for one test
and installed only into the test books."""
from __future__ import annotations

import hashlib
import json

from pydantic import Field

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.plugins import Plugin, call_service

CALLER = "open_purchase_order_caller"
CARD = "import_purchase_order_elsewhere"


class ImportPurchaseOrderElsewhere(Input):
    order: dict = Field(description="The purchases import service's input, as it is.")


def _preview(ctx: Ctx, inp: ImportPurchaseOrderElsewhere) -> Preview:
    out = call_service(ctx, CALLER, "purchases.preview_import_purchase_order", inp.order)
    sh = Shown(ctx.currency)
    sh.line("Order", f"{out['import_ref']} from {out['supplier']}")
    sh.book("Nothing posts to the books.")
    return Preview(sh.card(), hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest())


def _commit(ctx: Ctx, inp: ImportPurchaseOrderElsewhere, key: str) -> Result:
    out = call_service(ctx, CALLER, "purchases.import_purchase_order", inp.order)
    return Result(f"Made {out['number']}.", {"number": out["number"]})


CONTRACT = WriteContract(CARD, CALLER, "write", "Import a purchase order from elsewhere.",
                         ImportPurchaseOrderElsewhere, preview=_preview, commit=_commit,
                         find_by_operation_key=lambda ctx, key: None,
                         read_set=lambda ctx, inp: [("company", ctx.company_id)], moves_money=True)


def caller_plugin() -> Plugin:
    """The planted plugin, declaring both purchases import services."""
    from test_plugins import plug  # tests/ is on the path

    return plug(CALLER, contracts=[CONTRACT],
                declare={"depends": {"purchases": ">=0.0.1"},
                         "uses": ["purchases.preview_import_purchase_order", "purchases.import_purchase_order"]})
