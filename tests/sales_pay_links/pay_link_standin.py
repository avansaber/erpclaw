"""A planted payments plugin for the sales pay-link tests: it keeps links in memory, fills the
pay-link slot, and declares the two switch-off services, the undone document's service and the pay link
note. Nothing here ships: it is registered for one test and installed only into the test books."""
from __future__ import annotations

import hashlib

from pydantic import Field
from sqlalchemy import delete, select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Contract, Input, Preview, Result, Service, ServiceModel, Shown
from erpclaw_core.db import metadata
from erpclaw_core.manifest import ServiceDecl
from erpclaw_core.plugins import Plugin, call_service

from service_plugins import install, manifest  # tests/ is on the path

NAME = "payments"

TITLES = {"stripe": "Stripe", "paypal": "PayPal"}
LIVE = ("unknown", "made")

LINKS: dict[str, dict] = {}  # invoice number -> {"provider", "state", "url", "link_id"}
SWITCH_CALLS: list[str] = []  # provider ids the stand-in asked its provider to switch off


def reset() -> None:
    """Forget every planted link and call."""
    LINKS.clear()
    SWITCH_CALLS.clear()


def plant(number: str, provider: str = "stripe", state: str = "made", url: str | None = None,
          link_id: str | None = "link-1") -> dict:
    """Keep one link for the invoice number; a made link carries the provider's id and URL."""
    row = {"provider": provider, "state": state,
           "url": url if url is not None else f"https://pay.{provider}.example/{number}",
           "link_id": link_id}
    LINKS[number] = row
    return row


class SwitchOffIn(ServiceModel):
    invoice: str = Field(max_length=30)
    reason: str = Field(max_length=60)


class PreviewSwitchOffOut(ServiceModel):
    provider: str | None = None
    state: str | None = None
    words: str = ""


class SwitchOffOut(ServiceModel):
    switched_off: bool
    provider: str | None = None
    confirmed: bool = False


def preview_switch_off_link(ctx: Ctx, inp: SwitchOffIn) -> dict:
    """The invoice's live link with the card's words, or nulls and no words."""
    row = LINKS.get(inp.invoice)
    if row is None or row["state"] not in LIVE:
        return {"provider": None, "state": None, "words": ""}
    title = TITLES.get(row["provider"], row["provider"])
    words = f"The {title} pay link of {inp.invoice} is switched off by this card."
    return {"provider": row["provider"], "state": row["state"], "words": words}


def switch_off_link(ctx: Ctx, inp: SwitchOffIn) -> dict:
    """Switch the invoice's live link off: a made link, or an unanswered one that has its provider
    id, goes through the provider; an unanswered one without an id just goes off. A paid, off or
    failed link, or none, is left as it is. Never refuses."""
    row = LINKS.get(inp.invoice)
    if row is None or row["state"] not in LIVE:
        return {"switched_off": False, "provider": row["provider"] if row is not None else None,
                "confirmed": False}
    row = dict(row, state="off")
    if row.get("link_id") is not None:
        SWITCH_CALLS.append(row["link_id"])
        row["confirmed"] = True
    else:
        row["confirmed"] = False
    LINKS[inp.invoice] = row
    return {"switched_off": True, "provider": row["provider"], "confirmed": row["confirmed"]}


class UndoneIn(ServiceModel):
    voucher_type: str = Field(max_length=40)
    number: str = Field(min_length=1, max_length=60)


class UndoneOut(ServiceModel):
    rows: int = Field(ge=0)


def document_undone(ctx: Ctx, inp: UndoneIn) -> dict:
    """No planted link names a posted provider row: nothing reads undone."""
    return {"rows": 0}


class NoteIn(ServiceModel):
    invoice: str = Field(max_length=40)


class NoteOut(ServiceModel):
    words: str = ""


def pay_link_note(ctx: Ctx, inp: NoteIn) -> dict:
    """No planted link is a paid one whose payment's posting was undone: no words."""
    return {"words": ""}


SERVICES = [Service("preview_switch_off_link", "read", SwitchOffIn, PreviewSwitchOffOut,
                    preview_switch_off_link),
            Service("switch_off_link", "write", SwitchOffIn, SwitchOffOut, switch_off_link),
            Service("document_undone", "write", UndoneIn, UndoneOut, document_undone),
            Service("pay_link_note", "read", NoteIn, NoteOut, pay_link_note)]


def plugin(loaded: Plugin | None = None) -> Plugin:
    """The stand-in, with its services. In the loaded payments plugin's place it keeps that
    plugin's tables and their migrations, as the loader asks of a plugin of that name."""
    owned = list(loaded.manifest.owned_tables) if loaded is not None else []
    return Plugin(manifest=manifest(NAME, version="0.0.1", depends={"sales": ">=0.0.1"}, owned_tables=owned,
                                    services=[ServiceDecl(name=s.name, effect=s.effect)
                                              for s in SERVICES]),
                  kind="business-module", services=list(SERVICES), artifact_digest="0" * 64,
                  migrations=loaded.migrations if loaded is not None else None)


def _take_out_loaded(monkeypatch) -> Plugin | None:
    """Take the loaded payments plugin out of the engine's registry for one test, so the stand-in registers under
    the same name; monkeypatch puts it back after the test. Every registry map that holds the plugin's entries
    loses them: the plugin, its place in the order, its contracts, metrics, reports and exports with their owner
    maps, its services and its slot fillers."""
    from erpclaw_core.plugins import REGISTRY

    loaded = REGISTRY.plugins.get(NAME)
    if loaded is None:
        return None
    monkeypatch.delitem(REGISTRY.plugins, NAME)
    monkeypatch.setattr(REGISTRY, "order", [n for n in REGISTRY.order if n != NAME])
    for owners, entries in ((REGISTRY.contract_plugin, REGISTRY.contracts),
                            (REGISTRY.metric_plugin, REGISTRY.metrics),
                            (REGISTRY.report_plugin, REGISTRY.reports),
                            (REGISTRY.export_plugin, REGISTRY.exports)):
        for key in [k for k, owner in owners.items() if owner == NAME]:
            monkeypatch.delitem(owners, key)
            monkeypatch.delitem(entries, key, raising=False)
    for key in [k for k in REGISTRY.services if k.startswith(f"{NAME}.")]:
        monkeypatch.delitem(REGISTRY.services, key)
    for fillers in REGISTRY.slots.values():
        if NAME in fillers:
            monkeypatch.delitem(fillers, NAME)
    return loaded


def install_into(monkeypatch, engine) -> None:
    """Register the stand-in in the loaded payments plugin's place and install it into the test books, with
    fresh links. New books record the loaded plugin; the stand-in's install record replaces that record, and the
    plugin's tables stay."""
    reset()
    install(monkeypatch, engine, _in_loaded_place(monkeypatch, engine))


def _in_loaded_place(monkeypatch, engine) -> Plugin:
    """The stand-in, ready to register in the loaded payments plugin's place: the loaded plugin leaves the
    registry for the test, and its install record leaves the test books."""
    loaded = _take_out_loaded(monkeypatch)
    with engine.begin() as conn:
        conn.execute(delete(m.plugin_install).where(m.plugin_install.c.name == NAME))
    return plugin(loaded)


def slot_filler(ctx: Ctx, invoice_id: str) -> dict | None:
    """The pay-link slot: the invoice's confirmed link, None without one."""
    inv = metadata.tables["sales_invoice"]
    number = ctx.conn.execute(select(inv.c.number).where(
        inv.c.company_id == ctx.company_id, inv.c.id == invoice_id)).scalar_one_or_none()
    if number is None:
        return None
    row = LINKS.get(number)
    if row is None or row["state"] != "made":
        return None
    return {"provider": row["provider"], "url": row["url"], "state": "made"}


def plant_slot(monkeypatch) -> None:
    """Fill the pay-link slot for one test."""
    from erpclaw_core.plugins import REGISTRY

    monkeypatch.setitem(REGISTRY.slots, "payment_link", {NAME: slot_filler})


# --- a caller that pays one invoice through the sales customer-payment service ---

CALLER = "link_pay_caller"


class PayInvoice(Input):
    invoice: str = Field(description="The invoice number.", max_length=30)


def _payment_input(ctx: Ctx, number: str) -> dict:
    inv_t = metadata.tables["sales_invoice"]
    inv = dict(ctx.conn.execute(select(inv_t).where(
        inv_t.c.company_id == ctx.company_id, inv_t.c.number == number)).mappings().one())
    bank = ledger.account_by_number(ctx, "1100")
    return {"customer_id": inv["customer_id"],
            "amount": {"value": format(inv["outstanding"], "f"), "currency": ctx.currency},
            "date": ctx.today.isoformat(), "account_id": bank["id"], "mode": "invoice",
            "invoice": number, "method": "card", "reference": f"provider-pay-{number}"}


def preview_pay(ctx: Ctx, inp: PayInvoice) -> Preview:
    out = call_service(ctx, CALLER, "sales.preview_customer_payment", _payment_input(ctx, inp.invoice))
    sh = Shown(ctx.currency)
    sh.line("Invoice", inp.invoice)
    sh.book("Paid through the provider.")
    return Preview(sh.card(), hashlib.sha256(repr(sorted(out.items())).encode()).hexdigest())


def commit_pay(ctx: Ctx, inp: PayInvoice, key: str) -> Result:
    out = call_service(ctx, CALLER, "sales.make_customer_payment", _payment_input(ctx, inp.invoice))
    return Result(f"Paid {inp.invoice}.", {"payment": out["number"]})


def pay_by_key(ctx: Ctx, key: str) -> Result | None:
    return None


def read_set_pay(ctx: Ctx, inp: PayInvoice) -> list[tuple[str, str]]:
    inv_t = metadata.tables["sales_invoice"]
    inv = dict(ctx.conn.execute(select(inv_t).where(
        inv_t.c.company_id == ctx.company_id, inv_t.c.number == inp.invoice)).mappings().one())
    bank = ledger.account_by_number(ctx, "1100")
    return [("company", ctx.company_id), ("sales_invoice", inv["id"]), ("party", inv["customer_id"]),
            ("account", bank["id"])]


def caller() -> Plugin:
    return Plugin(manifest=manifest(CALLER, contracts={"pay_invoice_through_provider": "write"},
                                    depends={"sales": ">=0.0.1"},
                                    uses=["sales.preview_customer_payment", "sales.make_customer_payment"]),
                  kind="business-module",
                  contracts=[Contract("pay_invoice_through_provider", CALLER, "write",
                                      "Pay one invoice through the sales customer-payment service.",
                                      PayInvoice, preview=preview_pay, commit=commit_pay,
                                      find_by_operation_key=pay_by_key, read_set=read_set_pay)],
                  artifact_digest="0" * 64)


def install_caller(monkeypatch, engine) -> None:
    """Register the caller and the stand-in, and install both into the test books."""
    reset()
    install(monkeypatch, engine, _in_loaded_place(monkeypatch, engine), caller())
