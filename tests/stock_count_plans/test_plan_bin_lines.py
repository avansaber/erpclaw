"""Count plans in a warehouse with bins, every step through the door: a plan freezes one line for each bin that holds
an item and one for the stock outside bins, the count sheet document names each line's place, and a sheet names the
plan lines it left out and the places that moved since the plan. A plan stored before plans knew bins still reads.
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from sqlalchemy import select, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "stock_count_sheets"))

from bin_count_books import D, DAY, HOME, binned, books, figures, item, ledger, put, received  # noqa: E402

from erpclaw_core import masters, models as m  # noqa: E402
from erpclaw_core.common import company_ctx, new_id  # noqa: E402
from erpclaw_core.db import read_only  # noqa: E402
from erpclaw_stock import count_sheet_document as document, service as stock, tables as t  # noqa: E402
from erpclaw_stock.count_plans import find_count_plan  # noqa: E402


def _document(engine, number: str) -> dict:
    with read_only(engine) as conn:
        return document.count_sheet(company_ctx(conn), document.CountSheetIn(number=number))


def _stored(engine, number: str) -> list[tuple]:
    """Each stored line of the plan as (line, bin code, outside bins, quantity, value)."""
    plan, line, place = t.count_plan, t.count_line, t.bin
    with read_only(engine) as conn:
        rows = conn.execute(select(line.c.line_no, place.c.code, line.c.outside_bins, line.c.expected_qty,
                                   line.c.expected_value).join(plan, plan.c.id == line.c.plan_id).outerjoin(
            place, place.c.id == line.c.bin_id).where(plan.c.number == number).order_by(line.c.line_no)).all()
    return [tuple(row) for row in rows]


def test_plan_freezes_each_bin_and_the_rest(engine, monkeypatch):
    """Tests 1, 3 and 8: 100 Widget at 12.00 in Main Warehouse, 60 in bin A-01 and 40 outside bins."""
    b = books(engine, monkeypatch)
    item(b, "Widget")
    received(b, {"item": "Widget", "quantity": "100", "rate": "12.00"})
    binned(b, "A-01", "B-02")
    put(b, "Widget", "60", "A-01")

    shown, posted = b.post("plan_stock_count", warehouse=HOME)
    assert figures(shown) == {"Widget @ A-01": ["60", "720.00"], "Widget @ unassigned": ["40", "480.00"],
                              "Total": ["1200.00"]}
    assert [row["value"] for row in shown["rows"] if row["label"].startswith("Widget")] == [
        "60 each, 720.00 USD", "40 each, 480.00 USD"]
    plan = posted["data"]["number"]
    assert posted["text"] == f"Planned the count of {HOME}: {plan}, 2 lines."
    assert _stored(engine, plan) == [(1, "A-01", False, D("60"), D("720.00")),
                                     (2, None, True, D("40"), D("480.00"))]
    # the plan read the bins and the item's bin row, so a move between them makes its card stale
    with read_only(engine) as conn:
        read = {(table, key) for table, key, _ in json.loads(conn.execute(select(m.approval.c.read_set_json).where(
            m.approval.c.id == shown["card_id"])).scalar_one())}
        bins = {row.id for row in conn.execute(select(t.bin.c.id)).all()}
        held = {row.id for row in conn.execute(select(t.bin_stock.c.id)).all()}
    assert {("stock_bin", key) for key in bins} | {("stock_bin_stock", key) for key in held} <= read

    model = _document(engine, plan)
    assert [column["title"] for column in model["table"]["columns"]] == [
        "Item", "Lot", "Bin", "Unit", "Books", "Counted"]
    assert model["table"]["rows"] == [
        {"item": "Widget", "lot": "", "bin": "A-01", "unit": "each", "books": "60", "counted": ""},
        {"item": "Widget", "lot": "", "bin": "unassigned", "unit": "each", "books": "40", "counted": ""}]

    # 5 more go into A-01 after the plan: the count sheet compares A-01 with A-01, and names the line it left out
    put(b, "Widget", "5", "A-01")
    shown, posted = b.post("record_count_sheet", plan=plan, lines=[{"item": "Widget", "bin": "A-01",
                                                                    "quantity": "65"}])
    assert figures(shown) == {"Widget @ A-01": ["65", "65", "0"]}
    assert shown["warnings"] == ["Widget @ A-01 moved since the plan: planned 60, books now 65.",
                                 "1 line not counted: Widget @ unassigned."]
    assert posted["text"].endswith("the count matches the books; nothing posts.")
    assert ledger(posted) == []
    assert b.places("Widget") == {"A-01": D("65"), "B-02": D("0"), "unassigned": D("35")}
    no = b.refused("record_count_sheet", plan=plan, lines=[{"item": "Widget", "bin": "unassigned", "quantity": "35"}])
    assert no["code"] == "count_already_entered"


# the columns a count plan and its line had before plans knew bins
OLD_PLAN = ("INSERT INTO stock_count_plan (id, company_id, number, warehouse_id, plan_date, created_at) "
            "VALUES (:id, :company, :number, :warehouse, :day, :at)")
OLD_LINE = ("INSERT INTO stock_count_line (id, company_id, plan_id, line_no, item_id, lot_id, currency, expected_qty, "
            "expected_value, head_seq) VALUES (:id, :company, :plan, 1, :item, NULL, 'USD', '100', '1200.00', :seq)")


def test_old_plan_still_reads(engine, monkeypatch):
    """Test 2, a guard: a plan stored in the old shape, one line with no bin, written with the old columns
    only. It reads as the whole warehouse, and in a warehouse with no bins its sheet works exactly as before."""
    b = books(engine, monkeypatch)
    item(b, "Widget")
    received(b, {"item": "Widget", "quantity": "100", "rate": "12.00"})
    number = "CP-2026-00001"
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        warehouse = next(row["id"] for row in stock.warehouses(ctx) if row["name"] == HOME)
        widget = masters.find_item(ctx, "Widget")["id"]
        seq = conn.execute(select(t.head.c.last_seq).where(t.head.c.warehouse_id == warehouse,
                                                           t.head.c.item_id == widget)).scalar_one()
        plan = new_id()
        conn.execute(text(OLD_PLAN), {"id": plan, "company": ctx.company_id, "number": number, "warehouse": warehouse,
                                      "day": date.fromisoformat(DAY), "at": datetime.now(timezone.utc)})
        conn.execute(text(OLD_LINE), {"id": new_id(), "company": ctx.company_id, "plan": plan, "item": widget,
                                      "seq": seq})
    with read_only(engine) as conn:
        found = find_count_plan(company_ctx(conn), number)
    assert [(line["line_no"], line["item"]["name"], line["lot"], line["expected_qty"], line["head_seq"])
            for line in found.lines] == [(1, "Widget", None, D("100"), seq)]
    [row] = _document(engine, number)["table"]["rows"]
    assert {key: row[key] for key in ("item", "lot", "unit", "books", "counted")} == {
        "item": "Widget", "lot": "", "unit": "each", "books": "100", "counted": ""}
    assert row.get("bin", "whole warehouse") == "whole warehouse"  # a line stored with no bin holds the warehouse

    shown, posted = b.post("record_count_sheet", plan=number, lines=[{"item": "Widget", "quantity": "98"}])
    assert figures(shown) == {"Widget": ["100", "98", "-2", "24.00"], "Difference Widget": ["24.00"],
                              "Total adjustment": ["-24.00"]}
    assert shown["warnings"] == []
    assert posted["data"]["plan"] == number
    assert sorted(ledger(posted)) == [("1300", "credit", "24.00"), ("5200", "debit", "24.00")]
    assert b.head("Widget") == (D("98"), D("1176.00"))
