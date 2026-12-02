"""A planted caller of the core, journal, transfer and bank services, for the service tests: cards that pay
suppliers, book entries, move money and take fed lines through the services, each preview from the service's
preview and each commit from its write. Nothing here ships: it is registered for one test and installed only
into the test books."""
from __future__ import annotations

import datetime as dt

from pydantic import Field

from erpclaw_core.common import Ctx, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, Source
from erpclaw_core.plugins import Plugin, call_service

NAME = "caller"
USES = ("core.preview_supplier_payment?", "core.make_supplier_payment?",
        "journal.preview_entry?", "journal.make_entry?",
        "transfer.preview_transfer?", "transfer.make_transfer?",
        "bank.preview_fed_lines?", "bank.take_fed_lines?")


def _money(value: str | None, currency: str) -> dict | None:
    return None if value is None else {"value": value, "currency": currency}


def _rows(out: dict) -> list[tuple[str, str]]:
    return [(table, key) for table, key in out["read_set"]]


def _by_key(ctx: Ctx, key: str) -> Result | None:
    return None


# --- paying a supplier through the core -------------------------------------


class PayOne(Input):
    supplier_id: str
    account_id: str
    amount: str = Field(max_length=20)
    currency: str = Field(default="USD", max_length=3)
    date: dt.date
    reference: str | None = Field(default=None, max_length=140)


def _pay_input(ctx: Ctx, inp: PayOne) -> dict:
    return {"supplier_id": inp.supplier_id, "account_id": inp.account_id,
            "amount": {"value": inp.amount, "currency": inp.currency},
            "date": inp.date.isoformat(), "reference": inp.reference}


def preview_pay(ctx: Ctx, inp: PayOne) -> Preview:
    out = call_service(ctx, NAME, "core.preview_supplier_payment", _pay_input(ctx, inp))
    sh = Shown(ctx.currency)
    sh.title("Pay a supplier")
    sh.line("Supplier", out["supplier"])
    sh.line("Amount", f"{out['amount']} {out['currency']}")
    sh.line("Still owed", out["owed_after"])
    return Preview(sh.card(), new_id())


def read_set_pay(ctx: Ctx, inp: PayOne) -> list[tuple[str, str]]:
    return _rows(call_service(ctx, NAME, "core.preview_supplier_payment", _pay_input(ctx, inp)))


def commit_pay(ctx: Ctx, inp: PayOne, key: str) -> Result:
    out = call_service(ctx, NAME, "core.make_supplier_payment", _pay_input(ctx, inp))
    return Result(f"Paid, {out['number']}.", {"id": out["id"], "number": out["number"]})


class PayLeg(Input):
    supplier_id: str
    amount: str = Field(max_length=20)
    currency: str = Field(default="USD", max_length=3)


class PayTwo(Input):
    account_id: str
    date: dt.date
    legs: list[PayLeg] = Field(min_length=2, max_length=2)


def _leg_input(ctx: Ctx, inp: PayTwo, leg: PayLeg) -> dict:
    return {"supplier_id": leg.supplier_id, "account_id": inp.account_id,
            "amount": {"value": leg.amount, "currency": leg.currency},
            "date": inp.date.isoformat(), "reference": None}


def preview_pay_two(ctx: Ctx, inp: PayTwo) -> Preview:
    sh = Shown(ctx.currency)
    sh.title("Pay two suppliers")
    for leg in inp.legs:
        out = call_service(ctx, NAME, "core.preview_supplier_payment", _leg_input(ctx, inp, leg))
        sh.line("Supplier", f"{out['supplier']}: {out['amount']} {out['currency']}")
    return Preview(sh.card(), new_id())


def read_set_pay_two(ctx: Ctx, inp: PayTwo) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for leg in inp.legs:
        rows += _rows(call_service(ctx, NAME, "core.preview_supplier_payment", _leg_input(ctx, inp, leg)))
    return sorted(set(rows))


def commit_pay_two(ctx: Ctx, inp: PayTwo, key: str) -> Result:
    numbers = [call_service(ctx, NAME, "core.make_supplier_payment", _leg_input(ctx, inp, leg))["number"]
               for leg in inp.legs]
    return Result(f"Paid, {', '.join(numbers)}.", {"numbers": numbers})


# --- booking an entry through the journal -----------------------------------


class EntryLine(Input):
    account_id: str
    debit: str | None = Field(default=None, max_length=20)
    credit: str | None = Field(default=None, max_length=20)


class RecordEntry(Input):
    date: dt.date
    memo: str | None = Field(default=None, max_length=200)
    lines: list[EntryLine] = Field(min_length=2, max_length=20)


def _entry_input(ctx: Ctx, inp: RecordEntry) -> dict:
    return {"date": inp.date.isoformat(), "memo": inp.memo,
            "lines": [{"account_id": ln.account_id, "debit": _money(ln.debit, ctx.currency),
                       "credit": _money(ln.credit, ctx.currency)} for ln in inp.lines]}


def preview_entry(ctx: Ctx, inp: RecordEntry) -> Preview:
    out = call_service(ctx, NAME, "journal.preview_entry", _entry_input(ctx, inp))
    sh = Shown(ctx.currency)
    sh.title("Book an entry")
    sh.line("Date", out["date"])
    sh.line("Total", f"{out['total_debit']} {out['currency']}")
    return Preview(sh.card(), new_id())


def read_set_entry(ctx: Ctx, inp: RecordEntry) -> list[tuple[str, str]]:
    return _rows(call_service(ctx, NAME, "journal.preview_entry", _entry_input(ctx, inp)))


def commit_entry(ctx: Ctx, inp: RecordEntry, key: str) -> Result:
    out = call_service(ctx, NAME, "journal.make_entry", _entry_input(ctx, inp))
    return Result(f"Posted, {out['number']}.", {"id": out["id"], "number": out["number"]})


# --- moving money through the transfer service ------------------------------


class MoveMoney(Input):
    source_id: str
    destination_id: str
    amount: str = Field(max_length=20)
    currency: str = Field(default="USD", max_length=3)
    date: dt.date
    memo: str | None = Field(default=None, max_length=200)


def _move_input(ctx: Ctx, inp: MoveMoney) -> dict:
    return {"source_id": inp.source_id, "destination_id": inp.destination_id,
            "amount": {"value": inp.amount, "currency": inp.currency},
            "date": inp.date.isoformat(), "memo": inp.memo}


def preview_move(ctx: Ctx, inp: MoveMoney) -> Preview:
    out = call_service(ctx, NAME, "transfer.preview_transfer", _move_input(ctx, inp))
    sh = Shown(ctx.currency)
    sh.title("Move money")
    sh.line("From", out["source"])
    sh.line("To", out["destination"])
    sh.line("Amount", f"{out['amount']} {out['currency']}")
    return Preview(sh.card(), new_id())


def read_set_move(ctx: Ctx, inp: MoveMoney) -> list[tuple[str, str]]:
    return _rows(call_service(ctx, NAME, "transfer.preview_transfer", _move_input(ctx, inp)))


def commit_move(ctx: Ctx, inp: MoveMoney, key: str) -> Result:
    out = call_service(ctx, NAME, "transfer.make_transfer", _move_input(ctx, inp))
    return Result(f"Moved, {out['number']}.", {"id": out["id"], "number": out["number"]})


# --- taking fed lines through the bank stub ---------------------------------


class FedLine(Input):
    line_id: str = Field(max_length=200)
    date: dt.date
    amount: str = Field(max_length=20)
    description: str = Field(default="", max_length=500)
    reference: str | None = Field(default=None, max_length=140)


class TakeLines(Input):
    account_id: str
    source: str = Field(max_length=200)
    card_key: str = Field(max_length=200)
    lines: list[FedLine] = Field(min_length=1, max_length=1000)


def _take_input(ctx: Ctx, inp: TakeLines) -> dict:
    return {"account_id": inp.account_id, "source": inp.source, "card_key": inp.card_key,
            "lines": [{"line_id": ln.line_id, "date": ln.date.isoformat(),
                       "amount": {"value": ln.amount, "currency": ctx.currency},
                       "description": ln.description, "reference": ln.reference} for ln in inp.lines]}


def preview_take(ctx: Ctx, inp: TakeLines) -> Preview:
    sh = Shown(ctx.currency)
    sh.title("Take fed lines")
    sh.line("Lines", str(len(inp.lines)))
    return Preview(sh.card(), new_id())


def read_set_take(ctx: Ctx, inp: TakeLines) -> list[tuple[str, str]]:
    return [("company", ctx.company_id), ("account", inp.account_id)]


def commit_take(ctx: Ctx, inp: TakeLines, key: str) -> Result:
    out = call_service(ctx, NAME, "bank.take_fed_lines", _take_input(ctx, inp))
    return Result(f"Took {out['added']} lines.", {"statement": out["statement"]})


CONTRACTS = [
    Contract("caller_pay_supplier", NAME, "write", "Pay a supplier (a planted caller).", PayOne,
             preview=preview_pay, commit=commit_pay, find_by_operation_key=_by_key, read_set=read_set_pay),
    Contract("caller_pay_two", NAME, "write", "Pay two suppliers on one card (a planted caller).", PayTwo,
             preview=preview_pay_two, commit=commit_pay_two, find_by_operation_key=_by_key,
             read_set=read_set_pay_two),
    Contract("caller_record_entry", NAME, "write", "Book an entry (a planted caller).", RecordEntry,
             preview=preview_entry, commit=commit_entry, find_by_operation_key=_by_key, read_set=read_set_entry),
    Contract("caller_move_money", NAME, "write", "Move money (a planted caller).", MoveMoney,
             preview=preview_move, commit=commit_move, find_by_operation_key=_by_key, read_set=read_set_move),
    Contract("caller_take_lines", NAME, "write", "Take fed lines (a planted caller).", TakeLines,
             preview=preview_take, commit=commit_take, find_by_operation_key=_by_key, read_set=read_set_take),
]


def plugin() -> Plugin:
    manifest = Manifest(name=NAME, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{NAME}",
                        licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
                        engine=">=0.0.1", after_core_revision="0004", depends={}, conflicts=[],
                        owned_tables=[], contracts={c.name: c.effect for c in CONTRACTS}, calls=[],
                        events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
                        capabilities=Capabilities(network=[], files=[]), metrics=[], uses=list(USES))
    return Plugin(manifest=manifest, kind="business-module", contracts=list(CONTRACTS), artifact_digest="0" * 64)
