"""A planted maker plugin for the make-invoice tests: one card that makes invoices through the sales services,
and the cancel check the sales cancel card asks. Nothing here ships: it is registered for one test and installed
only into the test books.
"""
from __future__ import annotations

import hashlib
import json

from pydantic import Field

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Input, Preview, Result, Service, ServiceModel, Shown, WriteContract
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin, call_service

NAME = "invoice_maker"
CARD = "make_test_invoices"
CHECK = "check_cancel"

ANSWER = {"allow": True, "text": ""}  # what the cancel check answers; each test sets this first


class MakerManifest(Manifest):
    cancel_check: str | None = None


def manifest(**over) -> MakerManifest:
    base = dict(name=NAME, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{NAME}",
                licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
                engine=">=0.0.1", after_core_revision="0004", depends={"sales": ">=0.0.1"}, conflicts=[],
                owned_tables=[], contracts={CARD: "write"}, calls=[],
                events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
                capabilities=Capabilities(network=[], files=[]), metrics=[],
                services=[ServiceDecl(name=CHECK, effect="read")],
                # stock.issue, optional: a stock line on a made invoice issues in this card's commit, and
                # the stock write runs only for a card that declares it
                uses=["sales.preview_make_invoice", "sales.make_invoice", "sales.invoice_state",
                      "stock.issue?"])
    base.update(over)
    return MakerManifest(**base)


class MakeTestInvoices(Input):
    invoices: list[dict] = Field(min_length=1)


def _planned(ctx: Ctx, invoices: list[dict]) -> list[dict]:
    return [call_service(ctx, NAME, "sales.preview_make_invoice", d) for d in invoices]


def preview_make(ctx: Ctx, inp: MakeTestInvoices) -> Preview:
    outs = _planned(ctx, inp.invoices)
    sh = Shown(ctx.currency)
    for n, o in enumerate(outs, 1):
        sh.line(f"Invoice {n}", f"{o['total']} {ctx.currency}, due {o['due_date']}, "
                                f"{len(o['lines'])} posting lines")
    token = hashlib.sha256(json.dumps(outs, sort_keys=True, default=str).encode()).hexdigest()
    return Preview(sh.card(), token)


def commit_make(ctx: Ctx, inp: MakeTestInvoices, key: str) -> Result:
    outs = [call_service(ctx, NAME, "sales.make_invoice", d) for d in inp.invoices]
    numbers = [o["number"] for o in outs]
    return Result(f"Made {', '.join(numbers)}.", {"numbers": numbers, "count": len(numbers)})


def make_by_key(ctx: Ctx, key: str) -> Result | None:
    return None


def read_set_make(ctx: Ctx, inp: MakeTestInvoices) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = [("company", ctx.company_id)]
    for o in _planned(ctx, inp.invoices):
        rows.extend(tuple(r) for r in o["read_set"])
    return rows


CONTRACT = WriteContract(CARD, NAME, "write", "Make invoices through the sales services.", MakeTestInvoices,
                         preview=preview_make, commit=commit_make, find_by_operation_key=make_by_key,
                         read_set=read_set_make, amounts=("total",), moves_money=True)


class CheckCancelIn(ServiceModel):
    kind: str
    document_id: str
    number: str


class CheckCancelOut(ServiceModel):
    allow: bool
    text: str


def check_cancel(ctx: Ctx, inp: CheckCancelIn) -> dict:
    return {"allow": ANSWER["allow"], "text": ANSWER["text"]}


CHECK_SERVICE = Service(CHECK, "read", CheckCancelIn, CheckCancelOut, check_cancel)


def maker(with_check: bool = True) -> Plugin:
    plugin = Plugin(manifest=manifest(cancel_check=CHECK if with_check else None), kind="business-module",
                    contracts=[CONTRACT], services=[CHECK_SERVICE], artifact_digest="0" * 64)
    plugin.title = "Invoice Maker"
    return plugin
