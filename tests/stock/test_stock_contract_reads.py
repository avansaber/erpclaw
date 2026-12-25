"""Stock and warehouse read through the declared services: no loader registry, no foreign sales order table, no
private core names and no local card token builders. A reservation against a cancelled order is freed with the
sales plugin on and stands with it off; a new reservation against a named order needs the sales plugin.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import update

from erpclaw_core import approvals, models as core_models
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.contracts import state_token
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_stock import barcodes, catalog, reservations as rsv
from erpclaw_stock import warehouses as stock_warehouses
from erpclaw_warehouse import bins as warehouse_bins
from erpclaw_warehouse import confirm as warehouse_confirm
from erpclaw_warehouse import packing as warehouse_packing
from erpclaw_warehouse import picks as warehouse_picks

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "stock_reservations"))

from reservation_books import figures, fresh, refused, reserve, second_store  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
APPS = (ROOT / "plugins/erpclaw-stock/src/erpclaw_stock",
        ROOT / "plugins/erpclaw-warehouse/src/erpclaw_warehouse")

FORBIDDEN = (
    "REGISTRY",
    'metadata.tables["sales_order"]',
    'metadata.tables.get("sales_order")',
    "def _token",
    "masters._match",
    "masters._near",
    "masters._norm",
    "units._company_units",
    "payables._supplier",
    "payables._authorize",
    "_row_digest",
    "approval_scope._can_register",
    "approval_scope._related_issued",
    "contract_plugin.get",
)

# Bare private core names, in attribute or direct-import form. The stock app's own private helpers are other
# names, so a word-boundary match for these core names stays specific.
PRIVATE_WORDS = (
    "_match", "_near", "_norm", "_company_units", "_supplier", "_row_digest",
    "_can_register", "_related_issued", "_token",
)
PRIVATE_RE = re.compile(r"\b(?:" + "|".join(PRIVATE_WORDS) + r")\b")
SALES_TABLE_RE = re.compile(r"""tables\s*(?:\[|\.get\()\s*["']sales_order["']""")


def test_stock_and_warehouse_use_only_the_declared_services():
    hits = []
    for folder in APPS:
        for path in sorted(folder.rglob("*.py")):
            text = path.read_text()
            for needle in FORBIDDEN:
                if needle in text:
                    hits.append(f"{path.relative_to(ROOT)}: {needle}")
            if PRIVATE_RE.search(text):
                hits.append(f"{path.relative_to(ROOT)}: {PRIVATE_RE.search(text).group()}")
            if SALES_TABLE_RE.search(text):
                hits.append(f"{path.relative_to(ROOT)}: sales order table lookup")
    assert hits == []


def test_a_card_token_from_the_shared_builder_matches_the_old_formulas():
    assert state_token("a", "b", 3) == hashlib.sha256("a|b|3".encode()).hexdigest()
    card, rows = {"lines": []}, [("stock_head", "1")]
    text = json.dumps({"card": card, "rows": rows}, sort_keys=True, default=str)
    expected = hashlib.sha256(text.encode()).hexdigest()
    assert state_token(text) == expected


def _order(b, quantity: int = 10) -> str:
    _, out = b.run("create_sales_order", customer="Acme Corporation",
                   items=[{"item": "Widget", "quantity": quantity}], delivery_date="2026-11-30")
    assert out.status == "committed", out.text
    return out.data["number"]


def _free(b) -> str:
    with b.engine.connect() as conn:
        found = rsv.free_quantity(company_ctx(conn, company_id=b.company), b.ids["Widget"],
                                  b.ids["Main Warehouse"])
    return str(found["warehouses"][0]["free"])


def test_a_cancelled_order_frees_its_reservation(engine):
    b = fresh(engine)
    order = _order(b)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12", order=order)
    assert made.status == "committed", made.text
    assert _free(b) == "60"
    _, out = b.run("cancel_sales_order", order=order)
    assert out.status == "committed", out.text
    assert _free(b) == "100"
    # the release path reads the same cancellation: nothing is still open to free
    assert refused(b, "release_reservation", {"reservation": made.data["number"]}).code == "reservation_closed"


def test_the_hold_stands_when_the_sales_read_is_unavailable(engine, monkeypatch):
    b = fresh(engine)
    order = _order(b)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12", order=order)
    assert made.status == "committed", made.text

    assert _free(b) == "60"
    _, out = b.run("cancel_sales_order", order=order)
    assert out.status == "committed", out.text
    assert _free(b) == "100"

    def unavailable(ctx, numbers):
        raise Refusal("The sales app is not switched on in these books.", "plugin_not_enabled")

    monkeypatch.setattr(rsv, "_order_states", unavailable)
    # with the sales read unavailable the cancellation is not seen, so the hold stands
    assert _free(b) == "60"


def test_a_named_order_reservation_needs_the_sales_read(engine, monkeypatch):
    b = fresh(engine)
    order = _order(b)

    def unavailable(ctx, numbers):
        raise Refusal("The sales app is not switched on in these books.", "plugin_not_enabled")

    monkeypatch.setattr(rsv, "_order_states", unavailable)
    got = refused(b, "reserve_stock", {"item": "Widget", "quantity": "10", "purpose": "Job 12",
                                       "order": order})
    assert got.code == "plugin_not_enabled"


def test_an_unknown_order_number_is_refused(engine):
    b = fresh(engine)
    got = refused(b, "reserve_stock", {"item": "Widget", "quantity": "10", "purpose": "Job 12",
                                       "order": "SO-2026-00999"})
    assert got.code == "order_unknown"
    assert got.args[0] == "I can't find sales order 'SO-2026-00999'."


def test_a_pick_list_finds_its_order_by_the_issued_number(engine):
    b = fresh(engine)
    number = _order(b, quantity=5)
    card = approvals.propose(b.engine, REGISTRY.contracts["make_pick_list"],
                             {"order": f"  {number.lower()}  "}, company_id=b.company)
    assert card.status == "card", (card.status, card.text)
    assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"
    got = refused(b, "make_pick_list", {"order": "SO-2026-00999"})
    assert got.code == "order_unknown"
    assert got.args[0] == "I can't find sales order 'SO-2026-00999'."
    assert figures(card)["5 x Widget"] == ["5"]


def _old_token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def test_preview_tokens_match_the_old_formulas(engine):
    b = fresh(engine)
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        cat_inp = catalog.SetItemCategory(item="Widget", category="Fasteners / Metric")
        plan = catalog.plan_set_item_category(ctx, cat_inp)
        assert catalog.preview_set_item_category(ctx, cat_inp).state_token == _old_token(
            plan.item["id"], plan.stored, ",".join(plan.new))
        wh_inp = stock_warehouses.AddWarehouse(name="North Store", account="1131")
        name, account, default, filled = stock_warehouses._add_plan(ctx, wh_inp)
        assert stock_warehouses.preview_add_warehouse(ctx, wh_inp).state_token == _old_token(
            name, account["id"], account["number"], default, filled)
        bc_inp = barcodes.AddBarcode(code="5901234123457", item="Widget")
        bc_plan = barcodes._plan_add(ctx, bc_inp)
        bc_preview = barcodes.preview_add_barcode(ctx, bc_inp)
        bc_text = json.dumps({"card": bc_preview.card.as_dict(), "rows": barcodes._add_rows(ctx, bc_plan)},
                             sort_keys=True)
        assert bc_preview.state_token == hashlib.sha256(bc_text.encode()).hexdigest()
        bin_inp = warehouse_bins.AddBin(warehouse="Main Warehouse", code="A-01")
        bin_out = warehouse_bins._add_plan(ctx, bin_inp)["out"]
        bin_preview = warehouse_bins.preview_add_bin(ctx, bin_inp)
        bin_text = json.dumps({"card": bin_preview.card.as_dict(), "rows": bin_out["read_set"]},
                              sort_keys=True, default=str)
        assert bin_preview.state_token == hashlib.sha256(bin_text.encode()).hexdigest()


def _old_card_token(card_dict, rows, *, with_default: bool) -> str:
    text = json.dumps({"card": card_dict, "rows": rows}, sort_keys=True, default=str if with_default else None)
    return hashlib.sha256(text.encode()).hexdigest()


def test_remaining_preview_tokens_match_the_old_formulas(engine):
    b = fresh(engine)
    second_store(b)
    _, made_barcode = b.run("add_barcode", code="5901234123457", item="Widget")
    assert made_barcode.status == "committed", made_barcode.text
    _, made_bin = b.run("add_bin", warehouse="Main Warehouse", code="A-01")
    assert made_bin.status == "committed", made_bin.text
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        wh_inp = stock_warehouses.ChangeWarehouse(warehouse="Leeds", name="North Depot")
        row, new_name, move_default, old_default = stock_warehouses._change_plan(ctx, wh_inp)
        assert stock_warehouses.preview_change_warehouse(ctx, wh_inp).state_token == _old_token(
            row["id"], row["name"], new_name, move_default, old_default["id"] if old_default else None)
        rm_inp = barcodes.RemoveBarcode(code="5901234123457")
        rm_row, owner = barcodes._plan_remove(ctx, rm_inp)
        rm_preview = barcodes.preview_remove_barcode(ctx, rm_inp)
        assert rm_preview.state_token == _old_card_token(
            rm_preview.card.as_dict(), barcodes._remove_rows(ctx, rm_row, owner), with_default=False)
        rn_inp = warehouse_bins.RenameBin(warehouse="Main Warehouse", bin="A-01", code="A-02")
        rn_out = warehouse_bins._rename_plan(ctx, rn_inp)["out"]
        rn_preview = warehouse_bins.preview_rename_bin(ctx, rn_inp)
        assert rn_preview.state_token == _old_card_token(
            rn_preview.card.as_dict(), rn_out["read_set"], with_default=True)
        mv_inp = warehouse_bins.MoveBetweenBins(warehouse="Main Warehouse", item="Widget",
                                                quantity=Decimal("10"), to_bin="A-01")
        mv_out = warehouse_bins._stock(ctx, "preview_bin_move", **warehouse_bins._move_input(ctx, mv_inp))
        mv_preview = warehouse_bins.preview_move_between_bins(ctx, mv_inp)
        assert mv_preview.state_token == _old_card_token(
            mv_preview.card.as_dict(), mv_out["read_set"], with_default=True)
    order = _order(b, quantity=5)
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        pick_inp = warehouse_picks.MakePickList(order=order)
        pick_plan = warehouse_picks._plan(ctx, pick_inp)
        pick_preview = warehouse_picks.preview_make_pick_list(ctx, pick_inp)
        assert pick_preview.state_token == _old_card_token(
            pick_preview.card.as_dict(), pick_plan.read_set, with_default=True)
    _, made_pick = b.run("make_pick_list", order=order)
    assert made_pick.status == "committed", made_pick.text
    pick_number = made_pick.data["number"]
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        cancel_inp = warehouse_picks.CancelPickList(pick=pick_number)
        cancel_plan = warehouse_picks._cancel_plan(ctx, cancel_inp)
        cancel_preview = warehouse_picks.preview_cancel_pick_list(ctx, cancel_inp)
        assert cancel_preview.state_token == _old_card_token(
            cancel_preview.card.as_dict(), cancel_plan["read_set"], with_default=True)
        confirm_inp = warehouse_confirm.ConfirmPick(pick=pick_number)
        confirm_plan = warehouse_confirm._confirm_plan(ctx, confirm_inp)
        confirm_preview = warehouse_confirm.preview_confirm_pick(ctx, confirm_inp)
        assert confirm_preview.state_token == _old_card_token(
            confirm_preview.card.as_dict(), confirm_plan.read_set, with_default=True)
    _, confirmed = b.run("confirm_pick", pick=pick_number)
    assert confirmed.status == "committed", confirmed.text
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        pack_inp = warehouse_packing.PackPick(pick=pick_number, lines=[
            warehouse_packing.PackLine(item="Widget", quantity=Decimal("5"))])
        pack_plan = warehouse_packing._pack_plan(ctx, pack_inp)
        pack_preview = warehouse_packing.preview_pack_pick(ctx, pack_inp)
        assert pack_preview.state_token == _old_card_token(
            pack_preview.card.as_dict(), pack_plan.read_set, with_default=True)


def test_open_reservations_through_the_service_door(engine):
    b = fresh(engine)
    live = _order(b)
    cancelled = _order(b)
    _, made_live = reserve(b, item="Widget", quantity="10", purpose="Job 12", order=live)
    assert made_live.status == "committed", made_live.text
    _, made_cancelled = reserve(b, item="Widget", quantity="20", purpose="Job 13", order=cancelled)
    assert made_cancelled.status == "committed", made_cancelled.text
    _, made_plain = reserve(b, item="Widget", quantity="30", purpose="Job 14")
    assert made_plain.status == "committed", made_plain.text
    _, out = b.run("cancel_sales_order", order=cancelled)
    assert out.status == "committed", out.text
    assert rsv.DECLARES["uses"] == ["sales.order_states?", "sales.open_order_lines?"]
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        found = call_service(ctx, "manufacturing", "stock.open_reservations",
                             {"item": b.ids["Widget"], "warehouse": b.ids["Main Warehouse"]})
    assert {row["order_number"]: row["quantity"] for row in found["reservations"]} == {live: "10", None: "30"}
    read_set = {tuple(row) for row in found["read_set"]}
    assert {table for table, _ in read_set} >= {"stock_reservation"}
    assert {table for table, _ in read_set}.isdisjoint({"sales_order"})


def test_the_hold_stands_and_a_named_order_refuses_with_the_sales_app_off(engine):
    b = fresh(engine)
    order = _order(b)
    cancelled = _order(b)
    _, made = reserve(b, item="Widget", quantity="10", purpose="Job 12", order=order)
    assert made.status == "committed", made.text
    _, made_cancelled = reserve(b, item="Widget", quantity="40", purpose="Job 13", order=cancelled)
    assert made_cancelled.status == "committed", made_cancelled.text
    assert _free(b) == "50"
    _, out = b.run("cancel_sales_order", order=cancelled)
    assert out.status == "committed", out.text
    assert _free(b) == "90"  # with sales on, the cancelled order's hold is not counted
    with b.engine.begin() as conn:
        conn.execute(update(core_models.plugin_install).where(
            core_models.plugin_install.c.name == "sales").values(status="disabled"))
    # sales off: the cancellation is not read, so both holds count again
    assert _free(b) == "50"
    got = refused(b, "reserve_stock", {"item": "Widget", "quantity": "10", "purpose": "Job 12",
                                       "order": order})
    assert got.code == "plugin_not_enabled"
