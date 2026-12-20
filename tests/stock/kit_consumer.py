"""A planted consumer of stock's consume and receive-at-value pair and of their reversal, for the commit-path tests:
one card consumes goods and receives others at a total value under one voucher (stock's inventory lines plus the
owner's counter line in one posting), and one card reverses both through the reversal service, with the owner's
own `ledger.reverse` in the same commit."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown
from erpclaw_core.manifest import Capabilities, Events, Manifest, PUBLISHER, Source
from erpclaw_core.plugins import Plugin, call_service

NAME = "kitmaker"
USES = ("consume", "preview_consume", "receive_at_value", "preview_receive_at_value", "reverse_consumed",
        "preview_reverse_consumed")
VOUCHER = "planted_kit"
REVERSAL = "planted_kit:reversal"


class Make(Input):
    voucher: str
    posting_date: date
    consume: list[dict]
    receive: dict


class Unmake(Input):
    voucher: str
    reversal_date: date


def _lines(lines: list[dict]) -> list[ledger.Line]:
    return [ledger.Line(ln["account"], debit=Decimal(ln["debit"]), credit=Decimal(ln["credit"])) for ln in lines]


def _stamp(inp: Make) -> dict:
    return {"voucher_type": VOUCHER, "voucher": inp.voucher, "posting_date": inp.posting_date.isoformat()}


def _previews(ctx: Ctx, inp: Make) -> tuple[dict, dict]:
    return (call_service(ctx, NAME, "stock.preview_consume", {**_stamp(inp), "lines": inp.consume}),
            call_service(ctx, NAME, "stock.preview_receive_at_value", {**_stamp(inp), "line": inp.receive}))


def preview_make(ctx: Ctx, inp: Make) -> Preview:
    used, got = _previews(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Make a planted kit")
    sh.line("Consumed", f"{used['lines'][0]['cost']} {ctx.currency}")
    sh.line("Received", f"{got['line']['value']} {ctx.currency}")
    return Preview(sh.card(), new_id())


def read_set_make(ctx: Ctx, inp: Make) -> list[tuple[str, str]]:
    used, got = _previews(ctx, inp)
    return [("company", ctx.company_id), *[(tbl, key) for tbl, key in used["read_set"] + got["read_set"]]]


def commit_make(ctx: Ctx, inp: Make, key: str) -> Result:
    used = call_service(ctx, NAME, "stock.consume", {**_stamp(inp), "lines": inp.consume})
    got = call_service(ctx, NAME, "stock.receive_at_value", {**_stamp(inp), "line": inp.receive})
    lines = _lines(got["ledger_lines"]) + _lines(used["ledger_lines"])
    rest = sum((ln.debit - ln.credit for ln in lines), Decimal(0))
    counter = ledger.account_by_type(ctx, "stock_received_not_billed")["id"]
    if rest:  # the owner's own counter line takes what the stock lines leave
        lines.append(ledger.Line(counter, credit=rest) if rest > 0 else ledger.Line(counter, debit=-rest))
    ledger.post(ctx, inp.posting_date, VOUCHER, inp.voucher, lines, operation_key=key)
    return Result("Made.", {"consumed": used, "received": got})


def _reversal(inp: Unmake) -> dict:
    return {"original": {"voucher_type": VOUCHER, "voucher": inp.voucher}, "reversal_date": inp.reversal_date.isoformat()}


def preview_unmake(ctx: Ctx, inp: Unmake) -> Preview:
    out = call_service(ctx, NAME, "stock.preview_reverse_consumed", _reversal(inp))
    sh = Shown(ctx.currency)
    sh.title("Unmake a planted kit")
    sh.line("Mirrors", str(len(out["mirror_entries"])))
    return Preview(sh.card(), new_id())


def read_set_unmake(ctx: Ctx, inp: Unmake) -> list[tuple[str, str]]:
    out = call_service(ctx, NAME, "stock.preview_reverse_consumed", _reversal(inp))
    return [("company", ctx.company_id), *[(tbl, key) for tbl, key in out["read_set"]]]


def commit_unmake(ctx: Ctx, inp: Unmake, key: str) -> Result:
    out = call_service(ctx, NAME, "stock.reverse_consumed",
                       {**_reversal(inp), "reversal": {"voucher_type": REVERSAL, "voucher": inp.voucher}})
    posting = ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == VOUCHER,
        m.posting.c.voucher_id == inp.voucher)).scalar_one()
    ledger.reverse(ctx, posting, inp.reversal_date)
    return Result("Unmade.", {"out": out})


def _by_key(ctx: Ctx, key: str) -> Result | None:
    return None


MAKE = Contract("make_planted_kit", NAME, "write", "Consume goods and receive a kit at their value (planted).", Make,
                preview=preview_make, commit=commit_make, find_by_operation_key=_by_key, read_set=read_set_make)
UNMAKE = Contract("unmake_planted_kit", NAME, "write", "Reverse a planted kit's stock and posting (planted).",
                  Unmake, preview=preview_unmake, commit=commit_unmake, find_by_operation_key=_by_key,
                  read_set=read_set_unmake)
CONTRACTS = [MAKE, UNMAKE]


def plugin() -> Plugin:
    """The planted consumer, declaring the kit services, with a card for each write."""
    manifest = Manifest(name=NAME, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{NAME}",
                        licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
                        engine=">=0.0.1", after_core_revision="0004", depends={"stock": ">=0.0.1"}, conflicts=[],
                        owned_tables=[], contracts={c.name: c.effect for c in CONTRACTS}, calls=[],
                        events=Events(emits=[], consumes=[]), slots={}, voucher_types=[VOUCHER],
                        capabilities=Capabilities(network=[], files=[]), metrics=[],
                        uses=[f"stock.{s}" for s in USES])
    return Plugin(manifest=manifest, kind="business-module", contracts=list(CONTRACTS), artifact_digest="0" * 64)
