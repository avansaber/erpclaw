"""A planted consumer of the goods-in pair that names bins: a card that receives stock through the goods-in pair and
one that sends it back through the return-out pair, each posting the stock service's inventory lines against goods
received not billed. It declares the bin move among its uses, as a plugin that puts goods away into bins does; the
plain planted consumer of the stock tests does not."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from erpclaw_core import ledger
from erpclaw_core.common import Ctx, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown
from erpclaw_core.manifest import Capabilities, Events, Manifest, PUBLISHER, Source
from erpclaw_core.plugins import Plugin, call_service

NAME = "binreceiver"
USES = ("preview_receive", "receive_in", "preview_return_out", "return_out", "move_bin_stock")
RECEIPT_TYPE = "binned_receipt"
SENDBACK_TYPE = "binned_sendback"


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
    bin: str | None = None


def _receive_args(inp: Receive) -> dict:
    return {"voucher_type": RECEIPT_TYPE, "voucher": inp.voucher, "posting_date": inp.posting_date.isoformat(),
            "lines": inp.lines}


def _sendback_args(inp: SendBack) -> dict:
    args = {"voucher_type": SENDBACK_TYPE, "voucher": inp.voucher, "posting_date": inp.posting_date.isoformat(),
            "original": {"voucher": inp.original_voucher, "line": inp.original_line}, "qty": inp.qty}
    return {**args, "bin": inp.bin} if inp.bin is not None else args


def _card(title: str, rows: list[dict]) -> Preview:
    sh = Shown("USD")
    sh.title(title)
    for row in rows:
        sh.line(row["label"], row["value"])
    return Preview(sh.card(), new_id())


def _lines(lines: list[dict]) -> list[ledger.Line]:
    return [ledger.Line(ln["account"], debit=Decimal(ln["debit"]), credit=Decimal(ln["credit"])) for ln in lines]


def preview_receive_card(ctx: Ctx, inp: Receive) -> Preview:
    out = call_service(ctx, NAME, "stock.preview_receive", _receive_args(inp))
    return _card("Receive stock", [row for line in out["lines"] for row in line.get("card_rows", [])])


def read_set_receive(ctx: Ctx, inp: Receive) -> list[tuple[str, str]]:
    out = call_service(ctx, NAME, "stock.preview_receive", _receive_args(inp))
    return [("company", ctx.company_id), *[(tbl, key) for tbl, key in out["read_set"]]]


def commit_receive(ctx: Ctx, inp: Receive, key: str) -> Result:
    out = call_service(ctx, NAME, "stock.receive_in", _receive_args(inp))
    counter = ledger.account_by_type(ctx, "stock_received_not_billed")["id"]
    stock_lines = _lines(out["ledger_lines"])
    total = sum((ln.debit for ln in stock_lines), Decimal(0))
    ledger.post(ctx, inp.posting_date, RECEIPT_TYPE, inp.voucher, stock_lines + [ledger.Line(counter, credit=total)],
                operation_key=key)
    return Result("Received.", {"voucher": inp.voucher, "out": out})


def preview_sendback_card(ctx: Ctx, inp: SendBack) -> Preview:
    out = call_service(ctx, NAME, "stock.preview_return_out", _sendback_args(inp))
    return _card("Send stock back", out.get("card_rows", []) or [{"label": "Cost", "value": out["cost"]}])


def read_set_sendback(ctx: Ctx, inp: SendBack) -> list[tuple[str, str]]:
    out = call_service(ctx, NAME, "stock.preview_return_out", _sendback_args(inp))
    return [("company", ctx.company_id), *[(tbl, key) for tbl, key in out["read_set"]]]


def commit_sendback(ctx: Ctx, inp: SendBack, key: str) -> Result:
    out = call_service(ctx, NAME, "stock.return_out", _sendback_args(inp))
    counter = ledger.account_by_type(ctx, "stock_received_not_billed")["id"]
    stock_lines = _lines(out["ledger_lines"])
    total = sum((ln.credit for ln in stock_lines), Decimal(0))
    ledger.post(ctx, inp.posting_date, SENDBACK_TYPE, inp.voucher, stock_lines + [ledger.Line(counter, debit=total)],
                operation_key=key)
    return Result("Sent back.", {"voucher": inp.voucher, "out": out})


def _by_key(ctx: Ctx, key: str) -> Result | None:
    return None


RECEIVE = Contract("receive_binned_goods", NAME, "write", "Receive stock into bins through the goods-in pair.",
                   Receive, preview=preview_receive_card, commit=commit_receive, find_by_operation_key=_by_key,
                   read_set=read_set_receive)
SEND_BACK = Contract("send_binned_goods_back", NAME, "write", "Send stock back out of a bin through the return-out "
                     "pair.", SendBack, preview=preview_sendback_card, commit=commit_sendback,
                     find_by_operation_key=_by_key, read_set=read_set_sendback)
CONTRACTS = [RECEIVE, SEND_BACK]


def plugin(bins: bool = True) -> Plugin:
    """The planted consumer, declaring the goods-in pair and, unless `bins` is false, the bin move."""
    uses = [f"stock.{s}" for s in USES if bins or s != "move_bin_stock"]
    manifest = Manifest(name=NAME, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{NAME}",
                        licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
                        engine=">=0.0.1", after_core_revision="0004", depends={"stock": ">=0.0.1"}, conflicts=[],
                        owned_tables=[], contracts={c.name: c.effect for c in CONTRACTS}, calls=[],
                        events=Events(emits=[], consumes=[]), slots={}, voucher_types=[RECEIPT_TYPE, SENDBACK_TYPE],
                        capabilities=Capabilities(network=[], files=[]), metrics=[],
                        uses=uses)
    return Plugin(manifest=manifest, kind="business-module", contracts=list(CONTRACTS), artifact_digest="0" * 64)
