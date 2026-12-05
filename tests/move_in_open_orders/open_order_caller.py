"""A planted caller for the open-order tests: a plugin other than move-in that declares the sales import
services and calls the write in its own card's commit. Nothing here ships: it is registered for one test and
installed only into the test books."""
from __future__ import annotations

import hashlib
import json

from pydantic import Field

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.plugins import Plugin, call_service

CALLER = "open_order_caller"
CARD = "import_order_elsewhere"


class ImportElsewhere(Input):
    order: dict = Field(description="The sales import service's input, as it is.")


def _preview(ctx: Ctx, inp: ImportElsewhere) -> Preview:
    out = call_service(ctx, CALLER, "sales.preview_import_sales_order", inp.order)
    sh = Shown(ctx.currency)
    sh.line("Order", f"{out['import_ref']} for {out['customer']}")
    sh.book("Nothing posts to the books.")
    return Preview(sh.card(), hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest())


def _commit(ctx: Ctx, inp: ImportElsewhere, key: str) -> Result:
    out = call_service(ctx, CALLER, "sales.import_sales_order", inp.order)
    return Result(f"Made {out['number']}.", {"number": out["number"]})


CONTRACT = WriteContract(CARD, CALLER, "write", "Import a sales order from elsewhere.", ImportElsewhere,
                         preview=_preview, commit=_commit, find_by_operation_key=lambda ctx, key: None,
                         read_set=lambda ctx, inp: [("company", ctx.company_id)], moves_money=True)


def caller_plugin() -> Plugin:
    """The planted plugin, declaring both sales import services."""
    from test_plugins import plug  # tests/ is on the path

    return plug(CALLER, contracts=[CONTRACT],
                declare={"depends": {"sales": ">=0.0.1"},
                         "uses": ["sales.preview_import_sales_order", "sales.import_sales_order"]})
