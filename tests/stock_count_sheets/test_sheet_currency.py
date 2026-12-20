"""Sheet postings at the currency scale, with mocked reads, no database."""
import copy
import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

import pytest

from erpclaw_core import approvals, ledger, masters
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import service as s
from erpclaw_stock import count_sheets as o
from erpclaw_stock import count_stock as c
from erpclaw_stock.valuation import Group

D = Decimal
TODAY = dt.date(2026, 11, 15)


@pytest.fixture(params=["JPY", "KWD"])
def money_world(request, monkeypatch):
    currency = request.param
    ctx = SimpleNamespace(conn=SimpleNamespace(execute=lambda stmt: None),
                          company_id="co", company_name="Test Books",
                          currency=currency, today=TODAY, extra={})
    monkeypatch.setattr(c, "line_bin", lambda *args, **kwargs: None)  # the books hold no bins
    if currency == "JPY":
        qty, value, counted, loss = D(10), D(53), D(9), D(5)
    else:
        qty, value, counted, loss = D("10.625"), D("53.125"), D("9.625"), D("5.000")
    item = dict(id="wire", name="Copper Wire", unit="each", kind="stock")
    wh = dict(id="wh", name="Main Warehouse", account_id="inv", is_default=True)
    stock = dict(id="stock-wire", item_id="wire", method="moving_average",
                 default_warehouse_id="wh")
    head = dict(id="head-wire", qty=qty, value=value, last_date=dt.date(2026, 1, 1),
                last_seq=3)
    plan_row = dict(id="plan-1", number="CP-2026-00001", warehouse_id="wh",
                    plan_date=TODAY)
    planned = [dict(id="pl-1", plan_id="plan-1", line_no=1, item_id="wire",
                    lot_id=None, expected_qty=qty, expected_value=value, head_seq=3,
                    label="Copper Wire")]
    monkeypatch.setattr(masters, "find_item", lambda ctx, said: dict(item))
    monkeypatch.setattr(s, "stock_item", lambda ctx, iid: dict(stock))

    def pair(ctx, pairs, iid, wid, when, *, lock, dated=True):
        key = (iid, wid)
        if key not in pairs:
            pairs[key] = s.Pair(dict(stock), dict(wh), "inv", dict(head), qty,
                                value, [])
        return pairs[key]

    monkeypatch.setattr(s, "_pair", pair)
    monkeypatch.setattr(s, "_inventory_account_row",
                        lambda ctx, aid, name: dict(id="inv", number="1300", name="Inventory"))
    monkeypatch.setattr(ledger, "open_period",
                        lambda ctx, when: dict(id="period", fiscal_year_id="fy", status="open"))
    monkeypatch.setattr(ledger, "account_by_type",
                        lambda ctx, name: dict(id="adjust", number="5200",
                                               name="Stock Adjustment"))
    seen = {}
    monkeypatch.setattr(ledger, "check_post",
                        lambda ctx, when, kind, vid, lines: seen.setdefault("lines", lines))
    monkeypatch.setattr(o.integration, "system_of_record", lambda ctx, area: ("native", None))
    monkeypatch.setattr(REGISTRY, "contract_plugin", {o.NAME: "stock"})
    monkeypatch.setattr(o, "_read_plan", lambda ctx, number: (dict(plan_row),
                                                              [dict(r) for r in planned],
                                                              dict(wh), None))
    monkeypatch.setattr(o, "_find_plan_tables", lambda: (None, None))
    return SimpleNamespace(ctx=ctx, currency=currency, qty=qty, value=value,
                           counted=counted, loss=loss, seen=seen)


def test_loss_posts_at_currency_scale(money_world):
    ctx = money_world.ctx
    inp = o.RecordCountSheet.model_validate(dict(plan="CP-2026-00001", lines=[
        dict(item="Copper Wire", quantity=format(money_world.counted, "f"))]))
    plan = o.plan_sheet(ctx, inp)
    assert len(plan.moves) == 1 and plan.moves[0].direction == "out"
    if money_world.currency == "JPY":
        assert plan.moves[0].value == D(5)
        assert [(l.debit, l.credit) for l in plan.lines] == [(D(5), D(0)), (D(0), D(5))]
    else:
        assert plan.moves[0].value == D("5.000")
    card = o.preview_sheet(ctx, inp).card
    rows = dict(card.lines)
    if money_world.currency == "JPY":
        assert rows["Total adjustment"] == "-5 JPY"
    else:
        assert rows["Total adjustment"] == "-5.000 KWD"


def test_gain_posts_at_currency_scale(money_world):
    ctx = money_world.ctx
    if money_world.currency == "JPY":
        counted = D(11)
    else:
        counted = D("11.625")
    inp = o.RecordCountSheet.model_validate(dict(plan="CP-2026-00001", lines=[
        dict(item="Copper Wire", quantity=format(counted, "f"))]))
    plan = o.plan_sheet(ctx, inp)
    assert len(plan.moves) == 1 and plan.moves[0].direction == "in"
    assert plan.moves[0].value > 0
    card = o.preview_sheet(ctx, inp).card
    assert "Total adjustment" in dict(card.lines)
