"""The purchases import service answers move-in alone: another plugin that declares it is refused at the write, a
write outside an approved card is refused, and the preview writes nothing."""
from __future__ import annotations

import pytest

from erpclaw_core import approvals, models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_purchases.order_import import ImportPurchaseOrderIn, import_purchase_order

from service_plugins import install

from open_purchase_order_books import BOARD, SUPPLIER, books, id_of, order_count  # noqa: F401
from open_purchase_order_caller import CARD, caller_plugin


def _input(eng) -> dict:
    return {"supplier_id": id_of(eng, m.party, SUPPLIER), "delivery_date": "2026-11-20", "import_ref": "OLD-PO-7",
            "lines": [{"item_id": id_of(eng, m.item, BOARD), "quantity": "10", "rate": "30.00"}]}


def test_the_write_runs_only_inside_an_approved_move_in_card(books, monkeypatch):
    eng, _ = books
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            call_service(ctx, "move_in", "purchases.import_purchase_order", _input(eng))
        assert caught.value.code == "service_outside_commit"
        with pytest.raises(Refusal) as caught:
            import_purchase_order(ctx, ImportPurchaseOrderIn.model_validate(_input(eng)))
        assert caught.value.code == "not_approved"
        assert caught.value.message == "An open order is imported only inside the commit of an approved move-in card."
        out = call_service(ctx, "move_in", "purchases.preview_import_purchase_order", _input(eng))
    assert (out["order_id"], out["number"], out["total"], out["lines"], out["warnings"]) == (
        None, None, "300.00", [], [])
    assert [(i["item"], i["quantity"], i["rate"], i["amount"], i["account"], i["warehouse"]) for i in out["items"]] \
        == [("Circuit Board", "10", "30.00", "300.00", None, "Main Warehouse")]
    assert order_count(eng) == 0
    install(monkeypatch, eng, caller_plugin())
    card = approvals.propose(eng, REGISTRY.contracts[CARD], {"order": _input(eng)})
    assert card.status == "card", card.text
    done = approvals.approve(eng, card.approval_id, card.digest)
    assert done.status == "refused", (done.status, done.text)
    assert done.text.endswith("An open order is imported only inside the commit of an approved move-in card.")
    assert order_count(eng) == 0
