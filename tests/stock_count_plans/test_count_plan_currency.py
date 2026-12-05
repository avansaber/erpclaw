"""The plan's money figures at the books' scale: yen with no places, dinars with three."""
from decimal import Decimal

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import approvals, setup
from erpclaw_core.plugins import REGISTRY, load_plugins

from count_plan_helpers import DAY, card_figures

SCALES = {"JPY": "1200", "KWD": "1200.000"}


@pytest.fixture(params=["JPY", "KWD"])
def books(request, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    load_plugins()
    eng = empty_books()
    try:
        setup.create_company(eng, "Money Co", request.param)
        from erpclaw_core import masters
        from erpclaw_core.common import company_ctx
        from erpclaw_stock import service as stock

        with eng.begin() as conn:
            ctx = company_ctx(conn)
            stock.create_warehouse(ctx, "Main Warehouse", default=True)
            item = masters.create_item(ctx, "Copper Wire", Decimal("18.00"), "each")
            stock.make_stock_item(ctx, item, "fifo")
        card = approvals.propose(eng, REGISTRY.contracts["record_opening_stock"], {
            "lines": [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                       "quantity": "40", "rate": "30.00"}],
            "date": DAY})
        assert card.status == "card", card.text
        out = approvals.approve(eng, card.approval_id, card.digest)
        assert out.status == "committed", out.text
        yield eng, request.param
    finally:
        drop_everything(eng)
        eng.dispose()


def test_frozen_value_at_the_books_scale(books):
    engine, currency = books
    card = approvals.propose(engine, REGISTRY.contracts["plan_stock_count"],
                             {"warehouse": "Main Warehouse"})
    assert card.status == "card", card.text
    assert card_figures(card.card)["Copper Wire"] == ["40", SCALES[currency]]
    assert card_figures(card.card)["Total"] == [SCALES[currency]]
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert out.data == {"number": "CP-2026-00001"}
