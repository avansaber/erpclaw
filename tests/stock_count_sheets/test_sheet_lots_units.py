"""Lots, units and scans on a sheet, with mocked reads, no database."""
import copy
import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

import pytest

from erpclaw_core import approvals, ledger, masters
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import service as s
from erpclaw_stock import count_sheets as o
from erpclaw_stock import count_stock as c
from erpclaw_stock.lots import LotHand
from erpclaw_stock.valuation import Group

D = Decimal
TODAY = dt.date(2026, 11, 15)


@pytest.fixture
def lot_world(monkeypatch):
    ctx = SimpleNamespace(conn=SimpleNamespace(execute=lambda stmt: None),
                          company_id="co", company_name="Test Books",
                          currency="USD", today=TODAY, extra={})
    monkeypatch.setattr(c, "line_bin", lambda *args, **kwargs: None)  # the books hold no bins
    item = dict(id="jar", name="Glass Jar", unit="each", kind="stock",
                lot_tracked=True)
    wh = dict(id="wh", name="Main Warehouse", account_id="inv", is_default=True)
    stock = dict(id="stock-jar", item_id="jar", method="fifo",
                 default_warehouse_id="wh")
    qty, value = D(100), D("500.00")
    head = dict(id="head-jar", qty=qty, value=value, last_date=dt.date(2026, 1, 1),
                last_seq=3)
    # lot A-77 holds the whole 100 in the warehouse, as its one FIFO group below does
    monkeypatch.setattr(c, "lots_on_hand",
                        lambda ctx, iid, wid, valued=True: [LotHand("lot-a77", "A-77", None, qty, value, 3)])
    issue = s._issue_moves

    def lot_issue(ctx, lines, when, **kwargs):
        # a loss leaves the counted lot only; these books read no lot marks, so it is taken from the one group
        assert [line.get("lot") for line in lines] == ["A-77"]
        return issue(ctx, [{k: v for k, v in line.items() if k != "lot"} for line in lines], when, **kwargs)

    monkeypatch.setattr(s, "_issue_moves", lot_issue)
    plan_row = dict(id="plan-1", number="CP-2026-00001", warehouse_id="wh",
                    plan_date=TODAY)
    planned = [dict(id="pl-1", plan_id="plan-1", line_no=1, item_id="jar",
                    lot_id="lot-a77", expected_qty=qty, expected_value=value,
                    head_seq=3, label="Glass Jar lot A-77")]
    monkeypatch.setattr(masters, "find_item", lambda ctx, said: dict(item))
    monkeypatch.setattr(s, "stock_item", lambda ctx, iid: dict(stock))

    def pair(ctx, pairs, iid, wid, when, *, lock, dated=True):
        key = (iid, wid)
        if key not in pairs:
            pairs[key] = s.Pair(dict(stock), dict(wh), "inv", dict(head), qty,
                                value, [Group("g-a77", qty, value)])
        return pairs[key]

    monkeypatch.setattr(s, "_pair", pair)
    monkeypatch.setattr(s, "_inventory_account_row",
                        lambda ctx, aid, name: dict(id="inv", number="1300", name="Inventory"))
    monkeypatch.setattr(ledger, "open_period",
                        lambda ctx, when: dict(id="period", fiscal_year_id="fy", status="open"))
    monkeypatch.setattr(ledger, "account_by_type",
                        lambda ctx, name: dict(id="adjust", number="5200",
                                               name="Stock Adjustment"))
    monkeypatch.setattr(ledger, "check_post",
                        lambda ctx, when, kind, vid, lines: lines)
    monkeypatch.setattr(o.integration, "system_of_record", lambda ctx, area: ("native", None))
    monkeypatch.setattr(REGISTRY, "contract_plugin", {o.NAME: "stock"})
    monkeypatch.setattr(o, "_read_plan", lambda ctx, number: (dict(plan_row),
                                                              [dict(r) for r in planned],
                                                              dict(wh), None))
    monkeypatch.setattr(o, "_find_plan_tables", lambda: (None, None))
    monkeypatch.setattr(o, "_resolve_lot", lambda ctx, it, said, idx: {"id": "lot-a77", "number": "A-77"})
    monkeypatch.setattr(o, "_check_lot_tracked", lambda ctx, it, lot, idx: None)
    return SimpleNamespace(ctx=ctx, item=item, wh=wh, qty=qty, value=value)


def test_lot_line_counts_by_lot(lot_world):
    ctx = lot_world.ctx
    inp = o.RecordCountSheet.model_validate(dict(plan="CP-2026-00001", lines=[
        dict(item="Glass Jar", lot="A-77", quantity="90")]))
    plan = o.plan_sheet(ctx, inp)
    row = plan.observations[0]
    assert row.lot["id"] == "lot-a77" and row.lot["number"] == "A-77"
    assert (row.books_qty, row.counted, row.difference) == (D(100), D(90), D(-10))
    assert plan.moves[0].value == D("50.00")
    card = o.preview_sheet(ctx, inp).card
    rows = dict(card.lines)
    assert "Glass Jar lot A-77" in rows
    assert "Difference Glass Jar lot A-77" in rows


def test_lot_unknown(lot_world, monkeypatch):
    def missing(ctx, item, said, idx):
        raise Refusal(f"{said} is not a lot of {item['name']}.", "lot_unknown",
                      field=f"lines.{idx}.lot")

    monkeypatch.setattr(o, "_resolve_lot", missing)
    with pytest.raises(Refusal) as exc:
        o.plan_sheet(lot_world.ctx, o.RecordCountSheet.model_validate(
            dict(plan="CP-2026-00001", lines=[dict(item="Glass Jar", lot="Z-9",
                                                   quantity="90")])))
    assert exc.value.code == "lot_unknown"


def test_lot_on_plain_item_is_refused(monkeypatch):
    ctx = SimpleNamespace(conn=SimpleNamespace(execute=lambda stmt: None),
                          company_id="co", company_name="Test Books",
                          currency="USD", today=TODAY, extra={})
    item = dict(id="widget", name="Widget", unit="each", kind="stock")
    monkeypatch.setattr(masters, "find_item", lambda c, said: dict(item))
    monkeypatch.setattr(o, "_lot_table", lambda: None)
    with pytest.raises(Refusal) as exc:
        o._check_lot_tracked(ctx, item, {"id": "lot-1", "number": "A-1"}, 0)
    assert exc.value.code == "lot_not_tracked"


def test_unit_line_converts_before_difference(monkeypatch):
    ctx = SimpleNamespace(conn=SimpleNamespace(execute=lambda stmt: None),
                          company_id="co", company_name="Test Books",
                          currency="USD", today=TODAY, extra={})
    monkeypatch.setattr(c, "line_bin", lambda *args, **kwargs: None)  # the books hold no bins
    item = dict(id="nail", name="Nail", unit="each", kind="stock")
    wh = dict(id="wh", name="Main Warehouse", account_id="inv", is_default=True)
    stock = dict(id="stock-nail", item_id="nail", method="fifo",
                 default_warehouse_id="wh")
    qty, value = D(10000), D("300.00")
    head = dict(id="head-nail", qty=qty, value=value, last_date=dt.date(2026, 1, 1),
                last_seq=3)
    plan_row = dict(id="plan-1", number="CP-2026-00001", warehouse_id="wh",
                    plan_date=TODAY)
    planned = [dict(id="pl-1", plan_id="plan-1", line_no=1, item_id="nail",
                    lot_id=None, expected_qty=qty, expected_value=value, head_seq=3, label="Nail")]
    monkeypatch.setattr(masters, "find_item", lambda c, said: dict(item))
    monkeypatch.setattr(s, "stock_item", lambda c, iid: dict(stock))

    def pair(c, pairs, iid, wid, when, *, lock, dated=True):
        key = (iid, wid)
        if key not in pairs:
            pairs[key] = s.Pair(dict(stock), dict(wh), "inv", dict(head), qty,
                                value, [Group("g-nail", qty, value)])
        return pairs[key]

    monkeypatch.setattr(s, "_pair", pair)
    monkeypatch.setattr(s, "_inventory_account_row",
                        lambda c, aid, name: dict(id="inv", number="1300", name="Inventory"))
    monkeypatch.setattr(ledger, "open_period",
                        lambda c, when: dict(id="period", fiscal_year_id="fy", status="open"))
    monkeypatch.setattr(ledger, "account_by_type",
                        lambda c, name: dict(id="adjust", number="5200",
                                             name="Stock Adjustment"))
    monkeypatch.setattr(ledger, "check_post",
                        lambda c, when, kind, vid, lines: lines)
    monkeypatch.setattr(o.integration, "system_of_record", lambda c, area: ("native", None))
    monkeypatch.setattr(REGISTRY, "contract_plugin", {o.NAME: "stock"})
    monkeypatch.setattr(o, "_read_plan", lambda c, number: (dict(plan_row),
                                                            [dict(r) for r in planned],
                                                            dict(wh), None))
    monkeypatch.setattr(o, "_find_plan_tables", lambda: (None, None))

    class Units:
        @staticmethod
        def stock_quantity(c, it, quantity, unit):
            assert unit == "pack"
            return quantity * D(1000)

    monkeypatch.setattr(o, "_units_module", lambda: Units)
    inp = o.RecordCountSheet.model_validate(dict(plan="CP-2026-00001", lines=[
        dict(item="Nail", unit="pack", quantity="9")]))
    plan = o.plan_sheet(ctx, inp)
    row = plan.observations[0]
    assert row.counted == D(9000) and row.difference == D(-1000)
    assert plan.moves[0].value == D("30.00")


def test_scan_mismatch_is_refused(monkeypatch):
    ctx = SimpleNamespace(conn=SimpleNamespace(execute=lambda stmt: None),
                          company_id="co", company_name="Test Books",
                          currency="USD", today=TODAY, extra={})
    widget = dict(id="widget", name="Widget", unit="each", kind="stock")
    monkeypatch.setattr(masters, "find_item", lambda c, said: dict(widget))
    monkeypatch.setattr(masters, "_norm", lambda v: v.strip().casefold())
    monkeypatch.setattr(o, "_scan_helpers", lambda: (None, None))
    monkeypatch.setattr(o, "_barcode_row", lambda c, code: dict(item_id="widget", unit=None))
    import sqlalchemy as sa

    real_select = sa.select

    def fake_conn_execute(stmt):
        class Rows:
            def mappings(self):
                class Maps:
                    def one_or_none(self):
                        return dict(widget)

                return Maps()

        return Rows()

    ctx.conn.execute = fake_conn_execute
    monkeypatch.setattr(s, "company_item", lambda c, iid: dict(id="x"))
    line = o.CountSheetLine.model_validate(dict(item="Gadget", scan="5901234123457",
                                                quantity="48"))
    with pytest.raises(Refusal) as exc:
        o._resolve_item(ctx, line, 0)
    assert exc.value.code == "scan_mismatch"
