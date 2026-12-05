"""The sales import service answers move-in alone: another plugin that declares it is refused at the write,
a plugin that does not declare it is refused at the boundary, and a write outside an approved card is refused."""
from __future__ import annotations

from sqlalchemy import func, select

from erpclaw_core import approvals
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_sales import tables as t
from erpclaw_sales.order_import import ImportSalesOrderIn, import_sales_order

import pytest
from service_plugins import install

from open_order_books import books  # noqa: F401
from open_order_caller import CARD, caller_plugin


def _input(b) -> dict:
    return {"customer_id": b.ids["Hooli"], "delivery_date": "2026-11-20", "import_ref": "OLD-701",
            "lines": [{"item_id": b.ids["Copper Wire"], "quantity": "3", "delivered_before_move": "1"}]}


def _orders(b) -> int:
    with b.engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(t.order).where(
            t.order.c.company_id == b.company)).scalar_one()


def test_another_plugin_that_declares_the_service_is_refused_at_the_write(books, monkeypatch):
    b = books
    install(monkeypatch, b.engine, caller_plugin())
    card = approvals.propose(b.engine, REGISTRY.contracts[CARD], {"order": _input(b)}, company_id=b.company)
    assert card.status == "card", card.text
    out = approvals.approve(b.engine, card.approval_id, card.digest)
    assert out.status == "refused", (out.status, out.text)
    assert out.text.endswith("An open order is imported only inside the commit of an approved move-in card."), \
        out.text
    assert _orders(b) == 0


def test_the_write_refuses_outside_an_approved_card_and_an_undeclared_caller(books):
    b = books
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        with pytest.raises(Refusal) as caught:
            call_service(ctx, "move_in", "sales.import_sales_order", _input(b))
        assert caught.value.code == "service_outside_commit"
        with pytest.raises(Refusal) as caught:
            call_service(ctx, "reports", "sales.preview_import_sales_order", _input(b))
        assert caught.value.code == "undeclared_service"
        with pytest.raises(Refusal) as caught:
            import_sales_order(ctx, ImportSalesOrderIn.model_validate(_input(b)))
        assert caught.value.code == "not_approved"
    assert _orders(b) == 0


def test_the_preview_prices_the_lines_and_writes_nothing(books):
    b = books
    with b.engine.connect() as conn:
        out = call_service(company_ctx(conn, company_id=b.company), "move_in",
                           "sales.preview_import_sales_order", _input(b))
    assert (out["order_id"], out["number"], out["total"], out["lines"]) == (None, None, "84.00", [])
    assert [(i["item"], i["quantity"], i["delivered_before_move"], i["rate"], i["amount"]) for i in out["items"]] \
        == [("Copper Wire", "3", "1", "28.00", "84.00")], out
    assert ["party", b.ids["Hooli"]] in out["read_set"] and ["item", b.ids["Copper Wire"]] in out["read_set"]
    assert _orders(b) == 0
