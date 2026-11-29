"""Tax compute core: per-line tax math (``tax.compute``) and row storage (``tax.store``).

Fresh made-up books; rates are seeded through the rate actions. A planted
consumer calls both services the way sales will: the read service directly and
through a read contract, the write service only inside an approved commit.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, Source
from erpclaw_core.plugins import REGISTRY, Plugin, Registry, call_service, install_record
from erpclaw_tax import tables_lines as lt
from erpclaw_tax import tables_rates as rt


CONSUMER = "tax_consumer"


class ProbeTax(Input):
    payload: dict


def run_probe(ctx, inp: ProbeTax) -> Result:
    out = call_service(ctx, CONSUMER, "tax.compute", inp.payload)
    return Result(f"Tax total {out['total']}.", {"out": out})


class KeepTax(Input):
    payload: dict


def _token(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def preview_keep(ctx, inp: KeepTax) -> Preview:
    p = inp.payload
    sh = Shown(ctx.currency)
    sh.line("Voucher", f"{p['voucher_type']} {p['voucher_id']}")
    sh.line("Lines", str(len(p["lines"])))
    sh.book("Nothing is posted. Tax rows are stored.")
    sh.title("Keep tax rows")
    return Preview(sh.card(), _token(p))


def read_set_keep(ctx, inp: KeepTax) -> list[tuple[str, str]]:
    ids = sorted({t["tax_id"] for ln in inp.payload["lines"] for t in ln["taxes"]})
    return [("company", ctx.company_id), *(("tax_rate", i) for i in ids)]


def commit_keep(ctx, inp: KeepTax, key: str) -> Result:
    out = call_service(ctx, CONSUMER, "tax.store", inp.payload)
    return Result(f"Stored {out['taxes']} tax rows.", {"stored": out})


def keep_by_key(ctx, key: str) -> Result | None:
    return None


def _consumer_plugin() -> Plugin:
    contracts = [
        Contract("tax_probe", CONSUMER, "read", "Work out the tax on lines.", ProbeTax, run=run_probe),
        Contract("tax_keep", CONSUMER, "write", "Store tax rows.", KeepTax, preview=preview_keep,
                 commit=commit_keep, find_by_operation_key=keep_by_key, read_set=read_set_keep),
    ]
    return Plugin(
        manifest=Manifest(
            name=CONSUMER, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{CONSUMER}",
            licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
            engine=">=0.0.1", after_core_revision="0004", depends={"tax": ">=0.0.1"}, conflicts=[],
            owned_tables=[], contracts={c.name: c.effect for c in contracts}, calls=[],
            events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
            capabilities=Capabilities(network=[], files=[]), metrics=[],
            uses=["tax.compute", "tax.store"]),
        kind="business-module", contracts=contracts, artifact_digest="0" * 64)


@pytest.fixture
def consumer(engine, monkeypatch):
    plugin = _consumer_plugin()
    Registry().fill([REGISTRY.plugins[n] for n in REGISTRY.order] + [plugin])
    monkeypatch.setitem(REGISTRY.plugins, plugin.name, plugin)
    for c in plugin.contracts:
        monkeypatch.setitem(REGISTRY.contracts, c.name, c)
        monkeypatch.setitem(REGISTRY.contract_plugin, c.name, plugin.name)
    with engine.begin() as conn:
        install_record(conn, plugin)
    return engine


def approve_write(engine, contract, **args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    return card, approvals.approve(engine, card.approval_id, card.digest)


def add_rate(engine, **args):
    card, out = approve_write(engine, "add_tax_rate", **args)
    assert out.status == "committed", out.text
    return out


def compute(engine, payload):
    with engine.connect() as conn:
        return call_service(company_ctx(conn), CONSUMER, "tax.compute", payload)


def version_id(engine, name):
    with engine.connect() as conn:
        return conn.execute(select(rt.tax_rate.c.id).where(rt.tax_rate.c.name == name)).scalar_one()


def customer_id(engine, name):
    with engine.connect() as conn:
        return conn.execute(select(m.party.c.id).where(
            m.party.c.name == name, m.party.c.kind == "customer")).scalar_one()


def stored_counts(engine):
    with engine.connect() as conn:
        lines = conn.execute(select(func.count()).select_from(lt.tax_line)).scalar_one()
        links = conn.execute(select(func.count()).select_from(lt.tax_line_tax)).scalar_one()
    return lines, links


def test_excluded_percent(consumer):
    add_rate(consumer, name="VAT", rate="20")
    out = compute(consumer, {"customer_id": customer_id(consumer, "Hooli"), "document": "invoice",
                             "date": "2026-10-26",
                             "lines": [{"line": 1, "net": "270.00", "quantity": "3", "taxes": ["VAT"]}]})
    assert out["lines"][0]["line"] == 1
    assert out["lines"][0]["base"] == "270.00"
    assert out["lines"][0]["taxes"] == [{"tax": "VAT", "tax_id": version_id(consumer, "VAT"),
                                         "base": "270.00", "amount": "54.00"}]
    assert out["untaxed"] == "270.00"
    assert out["by_tax"] == [{"tax": "VAT", "base": "270.00", "amount": "54.00"}]
    assert out["total"] == "324.00"


def test_included_percent(consumer):
    add_rate(consumer, name="VAT", rate="6", price_included=True)
    out = compute(consumer, {"customer_id": customer_id(consumer, "Hooli"), "document": "invoice",
                             "date": "2026-10-26",
                             "lines": [{"line": 1, "net": "106.00", "quantity": "1", "taxes": ["VAT"]}]})
    assert out["lines"][0]["base"] == "100.00"
    assert [(t["tax"], t["base"], t["amount"]) for t in out["lines"][0]["taxes"]] == [("VAT", "100.00", "6.00")]
    assert (out["untaxed"], out["total"]) == ("100.00", "106.00")
    assert out["by_tax"] == [{"tax": "VAT", "base": "100.00", "amount": "6.00"}]


def test_odoo_two_included_taxes(consumer):
    add_rate(consumer, name="VAT-0", rate="0", price_included=True)
    add_rate(consumer, name="VAT-8", rate="8", price_included=True)
    out = compute(consumer, {"customer_id": customer_id(consumer, "Hooli"), "document": "invoice",
                             "date": "2026-10-26", "lines": [{"line": 1, "net": "124.40", "quantity": "1",
                                                              "taxes": ["VAT-8", "VAT-0"]}]})
    assert out["lines"][0]["base"] == "115.19"
    assert [(t["tax"], t["base"], t["amount"]) for t in out["lines"][0]["taxes"]] == [
        ("VAT-0", "124.40", "0.00"), ("VAT-8", "115.19", "9.21")]
    assert (out["untaxed"], out["total"]) == ("115.19", "124.40")
    assert [(t["tax"], t["base"], t["amount"]) for t in out["by_tax"]] == [
        ("VAT-0", "124.40", "0.00"), ("VAT-8", "115.19", "9.21")]


def test_tryton_supplier_bill(consumer):
    add_rate(consumer, name="VAT", kind="purchase", rate="10")
    out = compute(consumer, {"document": "bill", "date": "2026-10-26",
                             "lines": [{"line": 1, "net": "100.00", "quantity": "5", "taxes": ["VAT"]},
                                       {"line": 2, "net": "10.00", "quantity": "1", "taxes": []}]})
    assert [(ln["line"], ln["base"]) for ln in out["lines"]] == [(1, "100.00"), (2, "10.00")]
    assert [(t["tax"], t["amount"]) for t in out["lines"][0]["taxes"]] == [("VAT", "10.00")]
    assert out["lines"][1]["taxes"] == []
    assert out["untaxed"] == "110.00"
    assert out["by_tax"] == [{"tax": "VAT", "base": "100.00", "amount": "10.00"}]
    assert out["total"] == "120.00"


def test_two_taxes_on_one_line(consumer):
    add_rate(consumer, name="VAT-6", rate="6")
    add_rate(consumer, name="VAT-2", rate="2")
    out = compute(consumer, {"customer_id": customer_id(consumer, "Hooli"), "document": "invoice",
                             "date": "2026-10-26", "lines": [{"line": 1, "net": "100.00", "quantity": "1",
                                                              "taxes": ["VAT-6", "VAT-2"]}]})
    assert [(t["tax"], t["amount"]) for t in out["lines"][0]["taxes"]] == [
        ("VAT-2", "2.00"), ("VAT-6", "6.00")]
    assert (out["untaxed"], out["total"]) == ("100.00", "108.00")


def test_refusals_write_nothing(consumer):
    add_rate(consumer, name="OLD", rate="20", start="2026-01-01", end="2026-06-30")
    add_rate(consumer, name="PBT", kind="purchase", rate="10")
    add_rate(consumer, name="VAT", rate="20")
    hooli = customer_id(consumer, "Hooli")

    def refused(payload, code, message):
        with pytest.raises(Refusal) as e:
            compute(consumer, payload)
        assert e.value.code == code and e.value.message == message
        assert stored_counts(consumer) == (0, 0)

    base = {"customer_id": hooli, "document": "invoice", "date": "2026-10-26"}
    refused({**base, "lines": [{"line": 1, "net": "100.00", "quantity": "1", "taxes": ["OLD"]}]},
            "tax_expired", "OLD is not valid on 26 Oct 2026.")
    refused({**base, "lines": [{"line": 1, "net": "100.00", "quantity": "1", "taxes": ["PBT"]}]},
            "tax_not_for_sale", "PBT is a purchase tax; it cannot go on an invoice.")
    refused({**base, "lines": [{"line": 1, "net": "100.00", "quantity": "1", "taxes": ["NoSuch"]}]},
            "tax_unknown", "I can't find a tax called 'NoSuch'.")

    card, out = approve_write(consumer, "set_customer_tax_exempt", customer="Hooli", exempt=True)
    assert out.status == "committed"
    out = compute(consumer, {**base, "lines": [
        {"line": 1, "net": "100.00", "quantity": "1", "taxes": ["VAT", "NoSuch"]}]})
    assert out["lines"] == [{"line": 1, "base": "100.00", "taxes": []}]
    assert (out["untaxed"], out["by_tax"], out["total"]) == ("100.00", [], "100.00")
    assert stored_counts(consumer) == (0, 0)


def test_store_writes_rows_and_second_store_refuses(consumer):
    add_rate(consumer, name="VAT", rate="20")
    out = compute(consumer, {"customer_id": customer_id(consumer, "Hooli"), "document": "invoice",
                             "date": "2026-10-26",
                             "lines": [{"line": 1, "net": "270.00", "quantity": "3", "taxes": ["VAT"]}]})
    vid = out["lines"][0]["taxes"][0]["tax_id"]
    voucher_id, line_id = new_id(), new_id()
    payload = {"voucher_type": "sales_invoice", "voucher_id": voucher_id, "posting_date": "2026-10-26",
               "direction": "out",
               "lines": [{"line_no": 1, "line_id": line_id, "owner_type": "sales_invoice_line",
                          "taxes": [{"tax_id": vid, "base": "270.00", "amount": "54.00"}]}]}
    card = approvals.propose(consumer, REGISTRY.contracts["tax_keep"], {"payload": payload})
    assert card.status == "card"
    done = approvals.approve(consumer, card.approval_id, card.digest)
    assert done.status == "committed", done.text

    with consumer.connect() as conn:
        links = [dict(r) for r in conn.execute(select(lt.tax_line_tax)).mappings()]
        lines = [dict(r) for r in conn.execute(select(lt.tax_line)).mappings()]
    assert len(links) == 1
    assert (links[0]["owner_type"], links[0]["owner_line_id"], links[0]["tax_rate_id"]) == (
        "sales_invoice_line", line_id, vid)
    assert len(lines) == 2
    base = next(r for r in lines if r["kind"] == "base")
    tax = next(r for r in lines if r["kind"] == "tax")
    for row in lines:
        assert (row["voucher_type"], row["voucher_id"], row["line_no"], row["tax_rate_id"],
                row["direction"], row["posting_date"]) == (
            "sales_invoice", voucher_id, 1, vid, "out", date(2026, 10, 26))
    assert (base["base"], base["amount"]) == (Decimal("270.00"), Decimal("270.00"))
    assert (tax["base"], tax["amount"]) == (Decimal("270.00"), Decimal("54.00"))

    again = approvals.propose(consumer, REGISTRY.contracts["tax_keep"], {"payload": payload})
    assert again.status == "card"
    with pytest.raises(IntegrityError):
        approvals.approve(consumer, again.approval_id, again.digest)
    assert stored_counts(consumer) == (2, 1)


def test_fixed_per_unit(consumer):
    add_rate(consumer, name="BOTTLE", fixed="2.50")
    out = compute(consumer, {"customer_id": customer_id(consumer, "Hooli"), "document": "invoice",
                             "date": "2026-10-26",
                             "lines": [{"line": 1, "net": "100.00", "quantity": "4", "taxes": ["BOTTLE"]}]})
    assert [(t["tax"], t["base"], t["amount"]) for t in out["lines"][0]["taxes"]] == [
        ("BOTTLE", "100.00", "10.00")]
    assert (out["untaxed"], out["total"]) == ("100.00", "110.00")


def test_dated_versions_match_the_document_date(consumer):
    add_rate(consumer, name="VAT", rate="20")
    card, out = approve_write(consumer, "change_tax_rate", tax="VAT", rate="25", start="2026-10-27")
    assert out.status == "committed"
    with consumer.connect() as conn:
        rows = {r["rate"]: r["id"] for r in
                conn.execute(select(rt.tax_rate).where(rt.tax_rate.c.name == "VAT")).mappings()}
    base = {"customer_id": customer_id(consumer, "Hooli"), "document": "invoice",
            "lines": [{"line": 1, "net": "100.00", "quantity": "1", "taxes": ["VAT"]}]}
    old = compute(consumer, {**base, "date": "2026-10-26"})
    new = compute(consumer, {**base, "date": "2026-10-27"})
    assert [(t["tax_id"], t["amount"]) for t in old["lines"][0]["taxes"]] == [(rows["20"], "20.00")]
    assert [(t["tax_id"], t["amount"]) for t in new["lines"][0]["taxes"]] == [(rows["25"], "25.00")]


def test_naming_a_tax_twice_counts_once(consumer):
    add_rate(consumer, name="VAT", rate="20")
    out = compute(consumer, {"customer_id": customer_id(consumer, "Hooli"), "document": "invoice",
                             "date": "2026-10-26", "lines": [{"line": 1, "net": "270.00", "quantity": "3",
                                                              "taxes": ["VAT", "VAT"]}]})
    assert [t["tax"] for t in out["lines"][0]["taxes"]] == ["VAT"]
    assert out["total"] == "324.00"


def test_store_outside_a_commit_is_refused(consumer):
    add_rate(consumer, name="VAT", rate="20")
    vid = version_id(consumer, "VAT")
    with consumer.connect() as conn:
        with pytest.raises(Refusal) as e:
            call_service(company_ctx(conn), CONSUMER, "tax.store",
                         {"voucher_type": "sales_invoice", "voucher_id": new_id(),
                          "posting_date": "2026-10-26", "direction": "out",
                          "lines": [{"line_no": 1, "line_id": new_id(), "owner_type": "sales_invoice_line",
                                     "taxes": [{"tax_id": vid, "base": "270.00", "amount": "54.00"}]}]})
    assert e.value.code == "service_outside_commit"
    assert stored_counts(consumer) == (0, 0)
