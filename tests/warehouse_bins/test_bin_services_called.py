"""Stock's bin services called from another plugin: a planted plugin that declares them reads a bin and its
quantities, and its own card takes goods out of a bin with no target, as a delivery of picked goods does. A caller
that does not declare them is refused, a write outside an approved card's commit is refused, and a card that did
not bind the bin rows it moves is refused as stale."""
from __future__ import annotations

import hashlib
import json

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, Source
from erpclaw_core.plugins import REGISTRY, Plugin, call_service
from service_plugins import install  # tests/ is on the path

from bin_books import approved, fresh, ledger_lines
from conftest import empty_books


USER = "binuser"
BIN_SERVICES = ("find_bin", "bin_quantities", "preview_bin_move", "move_bin_stock", "preview_make_bin", "make_bin",
                "preview_change_bin", "change_bin")


class TakeOut(Input):
    item: str
    warehouse: str
    bin: str
    quantity: str
    bind: bool = True


def _planned(ctx, inp: TakeOut) -> dict:
    return call_service(ctx, USER, "stock.preview_bin_move", {
        "item": inp.item, "warehouse": inp.warehouse, "from_bin": inp.bin, "quantity": inp.quantity, "out": True})


def _preview(ctx, inp: TakeOut) -> Preview:
    out = _planned(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Take goods out of a bin")
    for row in out["card_rows"]:
        sh.line(row["label"], row["value"])
    return Preview(sh.card(), hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest())


def _read_set(ctx, inp: TakeOut) -> list[tuple[str, str]]:
    rows = [("company", ctx.company_id)]
    return rows + [tuple(r) for r in _planned(ctx, inp)["read_set"]] if inp.bind else rows


def _commit(ctx, inp: TakeOut, key: str) -> Result:
    out = call_service(ctx, USER, "stock.move_bin_stock", {
        "item": inp.item, "warehouse": inp.warehouse, "from_bin": inp.bin, "quantity": inp.quantity, "out": True})
    return Result("Taken out.", {"left": out["from_place"]["after"], "to": out["to_place"]})


TAKE_OUT = Contract("take_out_of_bin", USER, "write", "Take goods out of a bin with no target.", TakeOut,
                    preview=_preview, commit=_commit, find_by_operation_key=lambda ctx, key: None,
                    read_set=_read_set)


def _user() -> Plugin:
    manifest = Manifest(name=USER, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{USER}",
                        licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
                        engine=">=0.0.1", after_core_revision="0004", depends={"stock": ">=0.0.1"}, conflicts=[],
                        owned_tables=[], contracts={TAKE_OUT.name: "write"}, calls=[], slots={},
                        voucher_types=[], capabilities=Capabilities(network=[], files=[]), metrics=[],
                        uses=[f"stock.{name}" for name in BIN_SERVICES])
    return Plugin(manifest=manifest, kind="business-module", contracts=[TAKE_OUT], artifact_digest="0" * 64)


@pytest.fixture
def books(engine, monkeypatch):
    b = fresh(engine)
    install(monkeypatch, b.engine, _user())
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="60", to_bin="A-01")
    return b


def _call(b, service: str, caller: str = USER, **inp) -> dict:
    with b.engine.connect() as conn:
        return call_service(company_ctx(conn, company_id=b.company), caller, f"stock.{service}", inp)


def test_another_plugin_reads_a_bin_and_its_quantities(books):
    b = books
    wh, item = b.ids["Main Warehouse"], b.ids["Widget"]
    found = _call(b, "find_bin", warehouse=wh, code="a-01")
    assert {k: found[k] for k in ("code", "kind", "active", "warehouse_name")} == {
        "code": "A-01", "kind": "bin", "active": True, "warehouse_name": "Main Warehouse"}
    got = _call(b, "bin_quantities", item=item, warehouse=wh)
    assert (got["on_hand"], got["value"], got["currency"]) == ("100", "1200.00", "USD")
    assert [(p["code"], p["qty"], p["value"]) for p in got["bins"]] == [("A-01", "60", "720.00")]
    assert (got["unassigned_qty"], got["unassigned_value"]) == ("40", "480.00")
    assert {table for table, _ in got["read_set"]} == {"stock_head", "stock_bin", "stock_bin_stock"}
    with pytest.raises(Refusal) as caught:
        _call(b, "find_bin", warehouse=wh, code="Z-9")
    assert (caught.value.code, caught.value.options) == ("bin_unknown", ["A-01"])


def test_a_caller_that_does_not_declare_them_and_a_write_outside_a_card_are_refused(books):
    b = books
    wh, item = b.ids["Main Warehouse"], b.ids["Widget"]
    with pytest.raises(Refusal) as caught:
        _call(b, "find_bin", caller="sales", warehouse=wh, code="A-01")
    assert caught.value.code == "undeclared_service"
    with pytest.raises(Refusal) as caught:
        _call(b, "move_bin_stock", item=item, warehouse=wh, from_bin=None, to_bin=None, quantity="1", out=False)
    assert caught.value.code == "service_outside_commit"


def test_a_card_of_another_plugin_takes_goods_out_of_a_bin(books):
    b = books
    wh, item = b.ids["Main Warehouse"], b.ids["Widget"]
    bin_id = _call(b, "find_bin", warehouse=wh, code="A-01")["bin"]
    lines_before = ledger_lines(b)
    shown, out = approved(b, "take_out_of_bin", item=item, warehouse=wh, bin=bin_id, quantity="20")
    assert [line for line in shown.card["lines"] if line[0] != "Company"] == [
        ["From A-01", "40 unit left"], ["Warehouse total", "100 unit, value 1200.00 USD, unchanged"]]
    assert out.data == {"left": "40", "to": None}
    got = _call(b, "bin_quantities", item=item, warehouse=wh)
    assert [(p["code"], p["qty"]) for p in got["bins"]] == [("A-01", "40")]
    assert ledger_lines(b) == lines_before
    with b.engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(m.approval).where(
            m.approval.c.company_id == b.company, m.approval.c.contract == "take_out_of_bin")).scalar_one() == 1
    with pytest.raises(Refusal) as caught:
        approvals.propose(b.engine, REGISTRY.contracts["take_out_of_bin"],
                          {"item": item, "warehouse": wh, "bin": bin_id, "quantity": "41"}, company_id=b.company)
    assert caught.value.code == "bin_short"


def test_a_card_that_did_not_bind_the_bin_rows_is_refused_as_stale(books):
    b = books
    wh, item = b.ids["Main Warehouse"], b.ids["Widget"]
    bin_id = _call(b, "find_bin", warehouse=wh, code="A-01")["bin"]
    shown = approvals.propose(b.engine, REGISTRY.contracts["take_out_of_bin"],
                              {"item": item, "warehouse": wh, "bin": bin_id, "quantity": "20", "bind": False},
                              company_id=b.company)
    out = approvals.approve(b.engine, shown.approval_id, shown.digest)
    assert out.status == "refused"
    assert out.data["code"] == "stale"
    got = _call(b, "bin_quantities", item=item, warehouse=wh)
    assert [(p["code"], p["qty"]) for p in got["bins"]] == [("A-01", "60")]
