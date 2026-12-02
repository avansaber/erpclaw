"""A planted consumer of the stock goods-in seams, for the commit-path tests: a card that receives stock through
the goods-in pair (the stock service's inventory lines plus the owner's counter line in one posting), and one that
sends stock back through the return-out pair. Its `tamper` switch makes the posting differ from what the stock
service returned, as the pre-commit comparison must catch."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from erpclaw_core import ledger
from erpclaw_core.common import Ctx, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown
from erpclaw_core.manifest import Capabilities, Events, Manifest, PUBLISHER, Source
from erpclaw_core.plugins import Plugin, call_service

NAME = "stockreceiver"
USES = ("preview_receive", "receive_in", "preview_return_out", "return_out", "goods_receipts")
RECEIPT_TYPE = "planted_receipt"
SENDBACK_TYPE = "planted_sendback"
ReceiveTamper = Literal["none", "drop_inventory", "off_by_cent"]
SendBackTamper = Literal["none", "off_by_cent"]


class Receive(Input):
    voucher: str
    posting_date: date
    lines: list[dict]
    tamper: ReceiveTamper = "none"


class SendBack(Input):
    voucher: str
    posting_date: date
    original_voucher: str
    original_line: int
    qty: str
    tamper: SendBackTamper = "none"


def _receive_args(inp: Receive) -> dict:
    return {"voucher_type": RECEIPT_TYPE, "voucher": inp.voucher,
            "posting_date": inp.posting_date.isoformat(), "lines": inp.lines}


def _sendback_args(inp: SendBack) -> dict:
    return {"voucher_type": SENDBACK_TYPE, "voucher": inp.voucher,
            "posting_date": inp.posting_date.isoformat(),
            "original": {"voucher": inp.original_voucher, "line": inp.original_line}, "qty": inp.qty}


def preview_receive_card(ctx: Ctx, inp: Receive) -> Preview:
    out = call_service(ctx, NAME, "stock.preview_receive", _receive_args(inp))
    sh = Shown(ctx.currency)
    sh.title("Receive stock")
    for n, line in enumerate(out["lines"], 1):
        sh.line(f"Line {n}", f"{line['value']} {line['currency']} into {line['name']}")
    return Preview(sh.card(), new_id())


def read_set_receive(ctx: Ctx, inp: Receive) -> list[tuple[str, str]]:
    out = call_service(ctx, NAME, "stock.preview_receive", _receive_args(inp))
    return [("company", ctx.company_id), *[(tbl, key) for tbl, key in out["read_set"]]]


def _lines(lines: list[dict]) -> list[ledger.Line]:
    return [ledger.Line(ln["account"], debit=Decimal(ln["debit"]), credit=Decimal(ln["credit"])) for ln in lines]


def commit_receive(ctx: Ctx, inp: Receive, key: str) -> Result:
    out = call_service(ctx, NAME, "stock.receive_in", _receive_args(inp))
    counter = ledger.account_by_type(ctx, "stock_received_not_billed")["id"]
    stock_lines = _lines(out["ledger_lines"])
    if inp.tamper == "drop_inventory":
        stock_lines = stock_lines[1:]  # the owner carries fewer debits than stock computed
    elif inp.tamper == "off_by_cent":
        first, rest = stock_lines[0], stock_lines[1:]
        stock_lines = [ledger.Line(first.account_id, debit=first.debit + Decimal("0.01"))] + rest
    total = sum((ln.debit for ln in stock_lines), Decimal(0))
    ledger.post(ctx, inp.posting_date, RECEIPT_TYPE, inp.voucher, stock_lines + [ledger.Line(counter, credit=total)],
                operation_key=key)
    return Result("Received.", {"voucher": inp.voucher, "out": out})


def preview_sendback_card(ctx: Ctx, inp: SendBack) -> Preview:
    out = call_service(ctx, NAME, "stock.preview_return_out", _sendback_args(inp))
    sh = Shown(ctx.currency)
    sh.title("Send stock back")
    sh.line("Cost", f"{out['cost']} {out['currency']}")
    return Preview(sh.card(), new_id())


def read_set_sendback(ctx: Ctx, inp: SendBack) -> list[tuple[str, str]]:
    out = call_service(ctx, NAME, "stock.preview_return_out", _sendback_args(inp))
    return [("company", ctx.company_id), *[(tbl, key) for tbl, key in out["read_set"]]]


def commit_sendback(ctx: Ctx, inp: SendBack, key: str) -> Result:
    out = call_service(ctx, NAME, "stock.return_out", _sendback_args(inp))
    counter = ledger.account_by_type(ctx, "stock_received_not_billed")["id"]
    stock_lines = _lines(out["ledger_lines"])
    if inp.tamper == "off_by_cent":
        [only] = stock_lines
        stock_lines = [ledger.Line(only.account_id, credit=only.credit + Decimal("0.01"))]
    total = sum((ln.credit for ln in stock_lines), Decimal(0))
    if stock_lines:  # a zero cost posts nothing at all, as a zero-cost delivery does
        ledger.post(ctx, inp.posting_date, SENDBACK_TYPE, inp.voucher,
                    stock_lines + [ledger.Line(counter, debit=total)], operation_key=key)
    return Result("Sent back.", {"voucher": inp.voucher, "out": out})


def _by_key(ctx: Ctx, key: str) -> Result | None:
    return None


RECEIVE = Contract("receive_planted_goods", NAME, "write", "Receive stock through the goods-in pair (planted).",
                   Receive, preview=preview_receive_card, commit=commit_receive, find_by_operation_key=_by_key,
                   read_set=read_set_receive)
SEND_BACK = Contract("send_planted_goods_back", NAME, "write", "Send stock back through the return-out pair "
                     "(planted).", SendBack, preview=preview_sendback_card, commit=commit_sendback,
                     find_by_operation_key=_by_key, read_set=read_set_sendback)
CONTRACTS = [RECEIVE, SEND_BACK]


def plugin() -> Plugin:
    """The planted consumer, declaring the goods-in seams, with a card for each write pair."""
    manifest = Manifest(name=NAME, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{NAME}",
                        licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
                        engine=">=0.0.1", after_core_revision="0004",
                        depends={"stock": ">=0.0.1"}, conflicts=[],
                        owned_tables=[], contracts={c.name: c.effect for c in CONTRACTS}, calls=[],
                        events=Events(emits=[], consumes=[]), slots={},
                        voucher_types=[RECEIPT_TYPE, SENDBACK_TYPE],
                        capabilities=Capabilities(network=[], files=[]), metrics=[],
                        uses=[f"stock.{s}" for s in USES])
    return Plugin(manifest=manifest, kind="business-module", contracts=list(CONTRACTS), artifact_digest="0" * 64)


__all__ = ["plugin", "NAME", "RECEIPT_TYPE", "SENDBACK_TYPE"]
