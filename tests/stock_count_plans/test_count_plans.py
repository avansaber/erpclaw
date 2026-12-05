"""Count plans on real books: frozen figures, refusals, and the folded card."""
import pytest

from erpclaw_core import approvals
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import count_plans as plans
from tests.support.books import new_ledger_lines, picture

from count_plan_helpers import DAY, card_figures, opening, run, stocked, three_lines


def test_plan_freezes_three_lines(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    stocked(engine)
    opening(engine, three_lines())
    before = picture(engine)
    card = approvals.propose(engine, REGISTRY.contracts["plan_stock_count"], {"warehouse": "Main Warehouse"})
    assert card.status == "card", card.text
    assert card.card["title"] == "Plan a stock count"
    assert card_figures(card.card) == {
        "Company": [], "Warehouse": [], "Date": [],
        "Circuit Board": ["40", "1200.00"], "Copper Wire": ["60", "1080.00"],
        "Motor Housing Unit": ["12", "792.00"], "Total": ["3072.00"]}
    assert card.card["books"] == ["Nothing posts to the books: a plan freezes the books' figures for the count."]
    assert [(entry["field"], entry["value"]) for entry in card.card["filled_in"]] == [("date", "2026-11-15")]
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert out.text == "Planned the count of Main Warehouse: CP-2026-00001, 3 lines."
    assert out.data == {"number": "CP-2026-00001"}
    assert new_ledger_lines(before, picture(engine)) == []


def test_plan_with_a_received_item_freezes_four_lines(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    stocked(engine)
    opening(engine, three_lines())
    run(engine, "add_item", {"name": "Widget", "price": "20.00", "unit": "each", "kind": "stock",
                             "valuation_method": "fifo"})
    run(engine, "add_supplier", {"name": "Elm Bearing Foundry"})
    run(engine, "record_goods_received",
        {"supplier": "Elm Bearing Foundry", "settlement": "still_owed", "warehouse": "Main Warehouse",
         "lines": [{"item": "Widget", "quantity": "50", "rate": "12.00"}]})
    card = approvals.propose(engine, REGISTRY.contracts["plan_stock_count"], {"warehouse": "Main Warehouse"})
    assert card.status == "card", card.text
    assert card_figures(card.card) == {
        "Company": [], "Warehouse": [], "Date": [],
        "Circuit Board": ["40", "1200.00"], "Copper Wire": ["60", "1080.00"],
        "Motor Housing Unit": ["12", "792.00"], "Widget": ["50", "600.00"], "Total": ["3672.00"]}
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert out.text == "Planned the count of Main Warehouse: CP-2026-00001, 4 lines."
    assert out.data == {"number": "CP-2026-00001"}


def test_second_open_plan_is_refused(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    stocked(engine)
    opening(engine, three_lines())
    run(engine, "plan_stock_count", {"warehouse": "Main Warehouse"})
    with pytest.raises(Refusal) as exc:
        approvals.propose(engine, REGISTRY.contracts["plan_stock_count"], {"warehouse": "Main Warehouse"})
    assert exc.value.code == "count_open"
    assert exc.value.message == ("Main Warehouse already has an open count plan, CP-2026-00001; "
                                 "enter its count first.")


def test_past_day_is_refused(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    stocked(engine)
    with pytest.raises(Refusal) as exc:
        approvals.propose(engine, REGISTRY.contracts["plan_stock_count"],
                           {"warehouse": "Main Warehouse", "date": "2026-11-14"})
    assert exc.value.code == "plan_date_past"


def test_past_day_is_refused_before_any_plan_is_read(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    stocked(engine)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        inp = plans.PlanStockCount.model_validate({"warehouse": "Main Warehouse", "date": "2026-11-14"})
        with pytest.raises(Refusal) as exc:
            plans.preview_count_plan(ctx, inp)
    assert exc.value.code == "plan_date_past"


def test_item_at_zero_is_left_out(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    stocked(engine)
    opening(engine, [{"item": "Copper Wire", "quantity": "10", "rate": "20.00"},
                     {"item": "Circuit Board", "quantity": "5", "rate": "30.00"}])
    run(engine, "write_off_stock", {"item": "Circuit Board", "quantity": "5", "reason": "damaged in storage"})
    card = approvals.propose(engine, REGISTRY.contracts["plan_stock_count"], {"warehouse": "Main Warehouse"})
    assert card.status == "card", card.text
    assert [label for label, _ in card.card["lines"]] == ["Company", "Warehouse", "Date", "Copper Wire", "Total"]
    assert card_figures(card.card)["Copper Wire"] == ["10", "200.00"]
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert out.text == "Planned the count of Main Warehouse: CP-2026-00001, 1 line."


def _many_items(engine, count):
    from decimal import Decimal

    from erpclaw_core import masters
    from erpclaw_core.common import company_ctx
    from erpclaw_stock import service as stock

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Warehouse", default=True)
        for n in range(1, count + 1):
            item = masters.create_item(ctx, f"Fold Item {n:02d}", Decimal("1.00"), "each")
            stock.make_stock_item(ctx, item, "fifo")


def test_more_than_sixty_lines_fold_the_card_but_store_all(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    _many_items(engine, 61)
    rows = [{"item": f"Fold Item {n:02d}", "quantity": "1", "rate": "1.00"} for n in range(1, 62)]
    for chunk in (rows[:20], rows[20:40], rows[40:60], rows[60:]):
        opening(engine, chunk)
    card = approvals.propose(engine, REGISTRY.contracts["plan_stock_count"], {"warehouse": "Main Warehouse"})
    assert card.status == "card", card.text
    labels = [label for label, _ in card.card["lines"]]
    assert labels[:4] == ["Company", "Warehouse", "Date", "Fold Item 01"]
    assert labels[-2:] == ["and 11 more lines", "Total"]
    assert len(labels) == 55
    figures = card_figures(card.card)
    assert figures["Fold Item 01"] == ["1", "1.00"]
    assert figures["and 11 more lines"] == ["11.00"]
    assert figures["Total"] == ["61.00"]
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert out.data == {"number": "CP-2026-00001"}
    with engine.connect() as conn:
        found = plans.find_count_plan(company_ctx(conn), "CP-2026-00001")
    assert [line["line_no"] for line in found.lines] == list(range(1, 62))
    assert found.entered_number is None
