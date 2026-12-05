"""A planted caller of the bank feed-line services, for one test at a time.

Its one card resolves a bank account number, asks the bank where the
given provider lines go, and on approval hands them over. Nothing here
ships: the tests register it for one test and install it into the test
books only.
"""
from __future__ import annotations

import datetime as dt

from pydantic import Field

from erpclaw_core import ledger
from erpclaw_core.common import Ctx, new_id
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, Source
from erpclaw_core.plugins import Plugin, call_service

NAME = "feedcaller"
USES = ("bank.preview_fed_lines", "bank.take_fed_lines")


class CallerLine(Input):
    line_id: str = Field(min_length=1, max_length=200)
    date: dt.date
    amount: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    reference: str | None = Field(default=None, max_length=140)


class CallerImport(Input):
    account: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1, max_length=200)
    lines: list[CallerLine] = Field(min_length=1, max_length=1000)


def _service_lines(ctx: Ctx, inp: CallerImport) -> list[dict]:
    return [{"line_id": ln.line_id, "date": ln.date.isoformat(),
             "amount": {"value": ln.amount, "currency": ctx.currency},
             "description": ln.description, "reference": ln.reference}
            for ln in inp.lines]


def _preview(ctx: Ctx, inp: CallerImport) -> dict:
    account_id = ledger.account_by_number(ctx, inp.account)["id"]
    return call_service(ctx, NAME, "bank.preview_fed_lines",
                        {"account_id": account_id, "source": inp.source,
                         "card_key": "preview", "lines": _service_lines(ctx, inp)})


def preview_import(ctx: Ctx, inp: CallerImport) -> Preview:
    out = _preview(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Import provider lines")
    sh.line("Statement", out["statement"])
    sh.line("New", "yes" if out["new_statement"] else "no")
    for pos, ln in enumerate(out["lines"], 1):
        sh.line(f"Line {pos}", ln["line_id"])
    sh.book("Nothing is posted; this only stores a draft statement.")
    return Preview(sh.card(), new_id())


def read_set_import(ctx: Ctx, inp: CallerImport) -> list[tuple[str, str]]:
    out = _preview(ctx, inp)
    return [(tbl, key) for tbl, key in out["read_set"]]


def commit_import(ctx: Ctx, inp: CallerImport, key: str) -> Result:
    account_id = ledger.account_by_number(ctx, inp.account)["id"]
    out = call_service(ctx, NAME, "bank.take_fed_lines",
                       {"account_id": account_id, "source": inp.source,
                        "card_key": key, "lines": _service_lines(ctx, inp)})
    return Result(f"Imported {out['added']} lines into {out['statement']}.",
                  {"statement": out["statement"], "added": out["added"],
                   "skipped": out["skipped"]})


def import_by_key(ctx: Ctx, key: str) -> Result | None:
    return None


CONTRACT = WriteContract(
    "feed_import", NAME, "write",
    "Import provider lines into a bank statement (a planted caller).",
    CallerImport, preview=preview_import, commit=commit_import,
    find_by_operation_key=import_by_key, read_set=read_set_import,
    moves_money=False, amounts=())


def plugin() -> Plugin:
    manifest = Manifest(name=NAME, version="1.0.0", publisher=PUBLISHER,
                        distribution=f"erpclaw-{NAME}", licence="GPL-3.0-only",
                        source=Source(repository="workspace", commit="workspace"),
                        engine=">=0.0.1", after_core_revision="0004",
                        depends={"bank": ">=0.0.1"}, conflicts=[],
                        owned_tables=[],
                        contracts={CONTRACT.name: CONTRACT.effect}, calls=[],
                        events=Events(emits=[], consumes=[]), slots={},
                        voucher_types=[], capabilities=Capabilities(network=[], files=[]),
                        metrics=[], uses=list(USES))
    return Plugin(manifest=manifest, kind="business-module",
                  contracts=[CONTRACT], artifact_digest="0" * 64)


def ensure_bank_services(monkeypatch) -> None:
    """Register the bank feed-line services when the bank plugin lacks them.

    On a tree where the bank plugin already declares them this does
    nothing. Else it extends the registered bank plugin for one test, so
    the planted caller can call them.
    """
    import dataclasses

    from erpclaw_bank import feed_lines
    from erpclaw_core.manifest import ServiceDecl
    from erpclaw_core.plugins import REGISTRY

    if "bank.preview_fed_lines" in REGISTRY.services:
        return
    bank = REGISTRY.plugins["bank"]
    decls = [ServiceDecl(name="preview_fed_lines", effect="read"),
             ServiceDecl(name="take_fed_lines", effect="write")]
    manifest = bank.manifest.model_copy(
        update={"services": [*bank.manifest.services, *decls]})
    patched = dataclasses.replace(
        bank, manifest=manifest, services=[*bank.services, *feed_lines.SERVICES])
    monkeypatch.setitem(REGISTRY.plugins, "bank", patched)
    for sv in feed_lines.SERVICES:
        monkeypatch.setitem(REGISTRY.services, f"bank.{sv.name}", sv)
