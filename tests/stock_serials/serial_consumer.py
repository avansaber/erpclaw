"""A planted consumer of the stock serial seams, for the commit-path tests: a card that receives stock through
the goods-in pair, one that sells stock through the issue service, one that takes goods back through the return
service, one that sends stock back through the return-out pair, and one that cancels a sale by reversal. It calls
the services directly with the serial fields the seams carry, running the seam's refusal first where the contract
wrappers run it, so the stale backstop and the pre-commit comparison run as they do for a consumer. Its number
lookup answers each of its vouchers by the voucher's own id, so a test names a document by the number it gives."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from erpclaw_core import ledger
from erpclaw_core.common import Ctx, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Service, ServiceModel, Shown
from erpclaw_core.manifest import Capabilities, Events, Manifest, PUBLISHER, ServiceDecl, Source
from erpclaw_core.plugins import Plugin
from erpclaw_stock import goods_in, service as stock
from erpclaw_stock.pass_through import refuse_unfilled

NAME = "serialtrade"
USES = ("preview_issue", "issue", "preview_return", "return_in", "preview_reverse", "reverse_movements",
        "preview_receive", "receive_in", "preview_return_out", "return_out", "choose_warehouse", "goods_receipts")
RECEIPT_TYPE = "serial_receipt"
SALE_TYPE = "serial_sale"
CREDIT_TYPE = "serial_credit"
SENDBACK_TYPE = "serial_sendback"
VOUCHER_TYPES = [RECEIPT_TYPE, SALE_TYPE, CREDIT_TYPE, SENDBACK_TYPE, "serial_reversal"]


class Receive(Input):
    voucher: str
    posting_date: date
    lines: list[dict]


class Sell(Input):
    voucher: str
    posting_date: date
    lines: list[dict]
    price: str


class Credit(Input):
    voucher: str
    posting_date: date
    original_voucher: str
    original_line: int
    qty: str
    serial: str | None = None


class SendBack(Input):
    voucher: str
    posting_date: date
    original_voucher: str
    original_line: int
    qty: str
    serial: str | None = None


class Cancel(Input):
    voucher: str
    reversal_date: date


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
    return Result("Received.", {"voucher": inp.voucher, "out": out})


def _issue_lines(inp: Sell) -> list[dict]:
    for n, ln in enumerate(inp.lines, 1):  # the seam's refusal first, as the contract wrappers run it
        refuse_unfilled(ln, ("serial",), line=n)
    return inp.lines


def preview_sell_card(ctx: Ctx, inp: Sell) -> Preview:
    out = stock.preview_issue(ctx, inp.posting_date, _issue_lines(inp))
    sh = Shown(ctx.currency)
    sh.title("Sell stock")
    for n, line in enumerate(out["lines"], 1):
        sh.line(f"Line {n}", f"cost {line['cost']} {line['currency']}")
    return Preview(sh.card(), new_id())


def read_set_sell(ctx: Ctx, inp: Sell) -> list[tuple[str, str]]:
    out = stock.preview_issue(ctx, inp.posting_date, _issue_lines(inp))
    return [("company", ctx.company_id), *[(tbl, key) for tbl, key in out["read_set"]]]


def commit_sell(ctx: Ctx, inp: Sell, key: str) -> Result:
    out = stock.issue(ctx, SALE_TYPE, inp.voucher, inp.posting_date, _issue_lines(inp))
    bank = ledger.account_by_type(ctx, "bank")["id"]
    sales = ledger.account_by_type(ctx, "income")["id"]
    price = Decimal(inp.price)
    lines = [ledger.Line(bank, debit=price), ledger.Line(sales, credit=price)]
    stock_lines = _lines(out["ledger_lines"])
    if lines + stock_lines:
        ledger.post(ctx, inp.posting_date, SALE_TYPE, inp.voucher, lines + stock_lines, operation_key=key)
    return Result("Sold.", {"voucher": inp.voucher, "out": out})


def _credit_args(inp: Credit) -> dict:
    args = {"voucher_type": CREDIT_TYPE, "voucher": inp.voucher, "posting_date": inp.posting_date,
            "original": {"voucher": inp.original_voucher, "line": inp.original_line}, "qty": inp.qty,
            "serial": inp.serial}
    refuse_unfilled(args, ("serial",))
    return args


def preview_credit_card(ctx: Ctx, inp: Credit) -> Preview:
    _credit_args(inp)
    out = stock.preview_return(ctx, inp.posting_date, inp.original_voucher, inp.original_line, inp.qty,
                               serial=inp.serial)
    sh = Shown(ctx.currency)
    sh.title("Take stock back")
    sh.line("Cost", f"{out['cost']} {out['currency']}")
    return Preview(sh.card(), new_id())


def read_set_credit(ctx: Ctx, inp: Credit) -> list[tuple[str, str]]:
    _credit_args(inp)
    out = stock.preview_return(ctx, inp.posting_date, inp.original_voucher, inp.original_line, inp.qty,
                               serial=inp.serial)
    return [("company", ctx.company_id), *[(tbl, key) for tbl, key in out["read_set"]]]


def commit_credit(ctx: Ctx, inp: Credit, key: str) -> Result:
    _credit_args(inp)
    out = stock.return_in(ctx, CREDIT_TYPE, inp.voucher, inp.posting_date, inp.original_voucher,
                          inp.original_line, inp.qty, serial=inp.serial)
    stock_lines = _lines(out["ledger_lines"])
    if stock_lines:
        ledger.post(ctx, inp.posting_date, CREDIT_TYPE, inp.voucher, stock_lines, operation_key=key)
    return Result("Taken back.", {"voucher": inp.voucher, "out": out})


def _sendback_input(inp: SendBack) -> goods_in.ReturnOutInput:
    return goods_in.ReturnOutInput(voucher_type=SENDBACK_TYPE, voucher=inp.voucher, posting_date=inp.posting_date,
                                   original={"voucher": inp.original_voucher, "line": inp.original_line},
                                   qty=inp.qty, serial=inp.serial)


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
    return Result("Sent back.", {"voucher": inp.voucher, "out": out})


def preview_cancel(ctx: Ctx, inp: Cancel) -> Preview:
    stock.preview_reverse(ctx, SALE_TYPE, inp.voucher, inp.reversal_date)
    sh = Shown(ctx.currency)
    sh.title("Cancel the sale")
    return Preview(sh.card(), new_id())


def read_set_cancel(ctx: Ctx, inp: Cancel) -> list[tuple[str, str]]:
    out = stock.preview_reverse(ctx, SALE_TYPE, inp.voucher, inp.reversal_date)
    return [("company", ctx.company_id), *[(tbl, key) for tbl, key in out["read_set"]]]


def commit_cancel(ctx: Ctx, inp: Cancel, key: str) -> Result:
    stock.reverse_movements(ctx, SALE_TYPE, inp.voucher, inp.reversal_date, "serial_reversal",
                            f"{inp.voucher}-rev")
    posting = ledger.posting_for_voucher(ctx, SALE_TYPE, inp.voucher)
    ledger.reverse(ctx, posting["id"], inp.reversal_date)
    return Result("Cancelled.", {"voucher": inp.voucher})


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


RECEIVE = Contract("receive_serial_goods", NAME, "write", "Receive stock through the goods-in pair (planted).",
                   Receive, preview=preview_receive_card, commit=commit_receive, find_by_operation_key=_by_key,
                   read_set=read_set_receive)
SELL = Contract("sell_serial_goods", NAME, "write", "Sell stock through the issue service (planted).", Sell,
                preview=preview_sell_card, commit=commit_sell, find_by_operation_key=_by_key, read_set=read_set_sell)
CREDIT = Contract("credit_serial_goods", NAME, "write", "Take stock back through the return service (planted).",
                  Credit, preview=preview_credit_card, commit=commit_credit, find_by_operation_key=_by_key,
                  read_set=read_set_credit)
SEND_BACK = Contract("send_serial_goods_back", NAME, "write", "Send stock back through the return-out pair "
                     "(planted).", SendBack, preview=preview_sendback_card, commit=commit_sendback,
                     find_by_operation_key=_by_key, read_set=read_set_sendback)
CANCEL = Contract("cancel_serial_sale", NAME, "write", "Cancel a planted stock sale.", Cancel,
                  preview=preview_cancel, commit=commit_cancel, find_by_operation_key=_by_key,
                  read_set=read_set_cancel)
CONTRACTS = [RECEIVE, SELL, CREDIT, SEND_BACK, CANCEL]


def plugin() -> Plugin:
    """The planted consumer, declaring the stock services its cards call, with a card for each write."""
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


__all__ = ["plugin", "NAME", "RECEIPT_TYPE", "SALE_TYPE", "CREDIT_TYPE", "SENDBACK_TYPE"]
