"""A planted consumer of the goods-in pair, for the pair-scan tests: a card that receives stock through the pair
and one that sends it back through the supplier return, posting the service's inventory lines with its own counter
line. Lines carry the scan the seams resolve. This module holds no tests."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from erpclaw_core import ledger
from erpclaw_core.common import Ctx, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Service, ServiceModel, Shown
from erpclaw_core.manifest import Capabilities, Events, Manifest, PUBLISHER, ServiceDecl, Source
from erpclaw_core.plugins import Plugin
from erpclaw_stock import goods_in

NAME = "scantrade"
USES = ("preview_receive", "receive_in", "preview_return_out", "return_out")
RECEIPT_TYPE = "scan_receipt"
SENDBACK_TYPE = "scan_sendback"
VOUCHER_TYPES = [RECEIPT_TYPE, SENDBACK_TYPE]


class Receive(Input):
    voucher: str
    posting_date: date
    lines: list[dict]


class SendBack(Input):
    voucher: str
    posting_date: date
    original_voucher: str
    original_line: int
    qty: str
    scan: str | None = None


def _receive_input(inp: Receive) -> goods_in.ReceiveInput:
    return goods_in.ReceiveInput(voucher_type=RECEIPT_TYPE, voucher=inp.voucher, posting_date=inp.posting_date,
                                 lines=[goods_in.ReceiveLineIn(**ln) for ln in inp.lines])


def preview_receive_card(ctx: Ctx, inp: Receive) -> Preview:
    out = goods_in.preview_receive(ctx, _receive_input(inp))
    sh = Shown(ctx.currency)
    sh.title("Receive stock")
    for n, line in enumerate(out["lines"], 1):
        sh.line(f"Line {n}", f"{line['value']} {line['currency']} into {line['name']}")
    return Preview(sh.card(), new_id())


def read_set_receive(ctx: Ctx, inp: Receive) -> list[tuple[str, str]]:
    out = goods_in.preview_receive(ctx, _receive_input(inp))
    return [("company", ctx.company_id), *[(tbl, key) for tbl, key in out["read_set"]]]


def _lines(lines: list[dict]) -> list[ledger.Line]:
    return [ledger.Line(ln["account"], debit=Decimal(ln["debit"]), credit=Decimal(ln["credit"])) for ln in lines]


def commit_receive(ctx: Ctx, inp: Receive, key: str) -> Result:
    out = goods_in.receive_in(ctx, _receive_input(inp))
    counter = ledger.account_by_type(ctx, "stock_received_not_billed")["id"]
    stock_lines = _lines(out["ledger_lines"])
    total = sum((ln.debit for ln in stock_lines), Decimal(0))
    ledger.post(ctx, inp.posting_date, RECEIPT_TYPE, inp.voucher, stock_lines + [ledger.Line(counter, credit=total)],
                operation_key=key)
    return Result("Received.", {"voucher": inp.voucher})


def _sendback_input(inp: SendBack) -> goods_in.ReturnOutInput:
    return goods_in.ReturnOutInput(voucher_type=SENDBACK_TYPE, voucher=inp.voucher,
                                   posting_date=inp.posting_date,
                                   original={"voucher": inp.original_voucher, "line": inp.original_line},
                                   qty=inp.qty, scan=inp.scan)


def preview_sendback_card(ctx: Ctx, inp: SendBack) -> Preview:
    out = goods_in.preview_return_out(ctx, _sendback_input(inp))
    sh = Shown(ctx.currency)
    sh.title("Send stock back")
    sh.line("Cost", f"{out['cost']} {out['currency']}")
    return Preview(sh.card(), new_id())


def read_set_sendback(ctx: Ctx, inp: SendBack) -> list[tuple[str, str]]:
    out = goods_in.preview_return_out(ctx, _sendback_input(inp))
    return [("company", ctx.company_id), *[(tbl, key) for tbl, key in out["read_set"]]]


def commit_sendback(ctx: Ctx, inp: SendBack, key: str) -> Result:
    out = goods_in.return_out(ctx, _sendback_input(inp))
    counter = ledger.account_by_type(ctx, "stock_received_not_billed")["id"]
    stock_lines = _lines(out["ledger_lines"])
    total = sum((ln.credit for ln in stock_lines), Decimal(0))
    if stock_lines:
        ledger.post(ctx, inp.posting_date, SENDBACK_TYPE, inp.voucher,
                    stock_lines + [ledger.Line(counter, debit=total)], operation_key=key)
    return Result("Sent back.", {"voucher": inp.voucher})


def _by_key(ctx: Ctx, key: str) -> Result | None:
    return None


class Pair(ServiceModel):
    voucher_type: str
    voucher_id: str


class NumbersIn(ServiceModel):
    pairs: list[Pair] = []
    number: str | None = None


class Number(ServiceModel):
    voucher_type: str
    voucher_id: str
    number: str


class NumbersOut(ServiceModel):
    numbers: list[Number] = []
    posting: Pair | None = None


def voucher_numbers(ctx: Ctx, inp: NumbersIn) -> dict:
    return {"numbers": [{"voucher_type": p.voucher_type, "voucher_id": p.voucher_id, "number": p.voucher_id}
                        for p in inp.pairs if p.voucher_type in VOUCHER_TYPES], "posting": None}


NUMBERS = Service("voucher_numbers", "read", NumbersIn, NumbersOut, voucher_numbers)


RECEIVE = Contract("receive_scanned_goods", NAME, "write", "Receive stock through the goods-in pair (planted).",
                   Receive, preview=preview_receive_card, commit=commit_receive, find_by_operation_key=_by_key,
                   read_set=read_set_receive)
SEND_BACK = Contract("send_scanned_goods_back", NAME, "write", "Send stock back through the return-out pair "
                     "(planted).", SendBack, preview=preview_sendback_card, commit=commit_sendback,
                     find_by_operation_key=_by_key, read_set=read_set_sendback)
CONTRACTS = [RECEIVE, SEND_BACK]


def plugin() -> Plugin:
    """The planted consumer, declaring the pair services its cards call, with a card for each write."""
    manifest = Manifest(name=NAME, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{NAME}",
                        licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
                        engine=">=0.0.1", after_core_revision="0004",
                        depends={"stock": ">=0.0.1"}, conflicts=[],
                        owned_tables=[], contracts={c.name: c.effect for c in CONTRACTS}, calls=[],
                        events=Events(emits=[], consumes=[]), slots={},
                        voucher_types=VOUCHER_TYPES,
                        capabilities=Capabilities(network=[], files=[]), metrics=[],
                        uses=[f"stock.{s}" for s in USES],
                        services=[ServiceDecl(name=NUMBERS.name, effect=NUMBERS.effect)])
    return Plugin(manifest=manifest, kind="business-module", contracts=list(CONTRACTS), services=[NUMBERS],
                  artifact_digest="0" * 64)


__all__ = ["plugin", "NAME", "RECEIPT_TYPE", "SENDBACK_TYPE"]
