"""A planted caller of the opening stock services, for the file-way tests: a card that previews the file's
opening stock and one that makes it, through the stock plugin's two services."""
from __future__ import annotations

from erpclaw_core.common import Ctx, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown
from erpclaw_core.manifest import Capabilities, Events, Manifest, PUBLISHER, Source
from erpclaw_core.plugins import Plugin, call_service
from pydantic import Field

NAME = "openingcaller"
USES = ("stock.preview_opening_stock", "stock.make_opening_stock")


class CallerLine(Input):
    item: str = Field(min_length=1, max_length=200)
    warehouse: str = Field(min_length=1, max_length=140)
    quantity: str = Field(min_length=1, max_length=40)
    rate: str = Field(min_length=1, max_length=40)


class CallOpening(Input):
    lines: list[CallerLine] = Field(min_length=1, max_length=500)


def _args(inp: CallOpening) -> dict:
    return {"lines": [line.model_dump() for line in inp.lines]}


def preview_call(ctx: Ctx, inp: CallOpening) -> Preview:
    out = call_service(ctx, NAME, "stock.preview_opening_stock", _args(inp))
    sh = Shown(ctx.currency)
    sh.title("Make opening stock from a file")
    sh.line("Total", f"{out['total']} {ctx.currency}")
    for row in out["details"][:20]:
        sh.line(row["item"], f"{row['quantity']} in {row['warehouse']} at {row['rate']}: {row['value']}")
    if len(out["details"]) > 20:
        sh.line("More", f"and {len(out['details']) - 20} more")
    return Preview(sh.card(), new_id())


def read_set_call(ctx: Ctx, inp: CallOpening) -> list[tuple[str, str]]:
    out = call_service(ctx, NAME, "stock.preview_opening_stock", _args(inp))
    return sorted({("company", ctx.company_id), *[(tbl, key) for tbl, key in out["read_set"]]})


def commit_call(ctx: Ctx, inp: CallOpening, key: str) -> Result:
    out = call_service(ctx, NAME, "stock.make_opening_stock", _args(inp))
    return Result(f"Made opening stock {out['number']}.",
                  {"number": out["number"], "voucher_id": out["voucher_id"], "total": out["total"]})


def _by_key(ctx: Ctx, key: str) -> Result | None:
    return None


CONTRACTS = [
    Contract("call_opening_stock", NAME, "write", "Make opening stock from a file (planted).", CallOpening,
             preview=preview_call, commit=commit_call, find_by_operation_key=_by_key, read_set=read_set_call),
]


def plugin() -> Plugin:
    manifest = Manifest(name=NAME, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{NAME}",
                        licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
                        engine=">=0.0.1", after_core_revision="0004", depends={"stock": ">=0.0.1"}, conflicts=[],
                        owned_tables=[], contracts={c.name: c.effect for c in CONTRACTS}, calls=[],
                        events=Events(emits=[], consumes=[]), slots={}, voucher_types=["planted_opening"],
                        capabilities=Capabilities(network=[], files=[]), metrics=[], uses=list(USES))
    return Plugin(manifest=manifest, kind="business-module", contracts=list(CONTRACTS), artifact_digest="0" * 64)
