"""Store requests: the ask and its read."""
import pytest
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import service as stock
from erpclaw_stock import stock_requests as req


@pytest.fixture
def two_stores(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        try:
            stock.create_warehouse(ctx, "Main Warehouse", default=True)
        except Refusal:
            pass
        try:
            stock.create_warehouse(ctx, "Leeds")
        except Refusal:
            pass
        item_id = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Copper Wire")).scalar_one()
        try:
            stock.make_stock_item(ctx, item_id, "moving_average")
        except Refusal:
            pass
    return True


def _propose(engine, args):
    return approvals.propose(engine, REGISTRY.contracts["request_stock"], args)


def test_ask_records_a_number(engine, two_stores):
    card = _propose(engine, {"source": "Main Warehouse", "target": "Leeds",
                             "lines": [{"item": "Copper Wire", "quantity": "10"}]})
    assert card.status == "card", (card.status, card.text)
    lines = {k: v for k, v in card.card["lines"]}
    assert lines["From"] == "Main Warehouse"
    assert lines["To"] == "Leeds"
    assert lines["Copper Wire"] == "10 unit"
    assert card.card["books"] == ["Nothing posts to the books: a request moves no stock."]
    assert card.card.get("filled_in", []) == []
    qtys = [a for a in card.card["amounts"] if a["kind"] == "quantity"]
    assert [(a["label"], a["value"]) for a in qtys] == [("Copper Wire", "10")]
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert out.data["number"].startswith("REQ-") and out.data["number"].endswith("-00001")
    assert out.text == f"Asked Main Warehouse for stock: {out.data['number']}."
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        found = req.find_request(ctx, out.data["number"])
        assert found["number"] == out.data["number"]
        assert req.open_quantities(ctx, out.data["number"]) is not None


def test_same_store_refuses(engine, two_stores):
    with pytest.raises(Refusal) as caught:
        _propose(engine, {"source": "Main Warehouse", "target": "Main Warehouse",
                          "lines": [{"item": "Copper Wire", "quantity": "10"}]})
    assert caught.value.code == "same_warehouse"


def test_item_twice_refuses(engine, two_stores):
    with pytest.raises(Refusal) as caught:
        _propose(engine, {"source": "Main Warehouse", "target": "Leeds",
                          "lines": [{"item": "Copper Wire", "quantity": "10"},
                                    {"item": "Copper Wire", "quantity": "2"}]})
    assert caught.value.code == "request_duplicate"


def test_service_item_refuses(engine, two_stores):
    with pytest.raises(Refusal) as caught:
        _propose(engine, {"source": "Main Warehouse", "target": "Leeds",
                          "lines": [{"item": "Circuit Board", "quantity": "10"}]})
    assert caught.value.code == "item_not_stock"


def test_read_open_request(engine, two_stores):
    card = _propose(engine, {"source": "Main Warehouse", "target": "Leeds",
                             "lines": [{"item": "Copper Wire", "quantity": "10"}]})
    out = approvals.approve(engine, card.approval_id, card.digest)
    number = out.data["number"]
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        answer = req.run_get_request(ctx, req.GetStockRequest(request=number))
    assert answer.data == {"number": number, "source": "Main Warehouse", "target": "Leeds",
                           "status": "open"}
    assert [(a.what, a.of, a.value) for a in answer.amounts] == [
        ("requested", "Copper Wire", "10"), ("sent", "Copper Wire", "0")]
    assert "10" in answer.text and " 0 " in f" {answer.text} "


def test_read_unknown_refuses(engine, two_stores):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            req.run_get_request(ctx, req.GetStockRequest(request="REQ-2026-00999"))
    assert caught.value.code == "request_unknown"


def test_card_through_door(engine, two_stores):
    from erpclaw_core import door

    with engine.connect() as conn:
        person = door.person(engine, "owner")
    played = door.act(engine, "request_stock",
                      {"source": "Main Warehouse", "target": "Leeds",
                       "lines": [{"item": "Copper Wire", "quantity": "10"}]},
                      person, "conv-test-door")
    assert played["kind"] == "card", played
    assert played["action"] == "request_stock"
    done = door.approve(engine, played["card_id"], played["digest"], person)
    assert done["kind"] == "posted", done
    assert done["data"]["number"].startswith("REQ-")


def test_read_through_door(engine, two_stores):
    from erpclaw_core import door

    card = _propose(engine, {"source": "Main Warehouse", "target": "Leeds",
                             "lines": [{"item": "Copper Wire", "quantity": "10"}]})
    number = approvals.approve(engine, card.approval_id, card.digest).data["number"]
    with engine.connect() as conn:
        person = door.person(engine, "owner")
    played = door.act(engine, "get_stock_request", {"request": number}, person, "conv-test-read")
    assert played["kind"] == "read", played
    assert played["data"]["status"] == "open"
