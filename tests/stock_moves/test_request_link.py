"""A move sent against a store request: its warehouses, its items and the quantities still open."""
from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal
from erpclaw_stock import stock_requests as req

import move_books as mb
from conftest import file_books


D = Decimal
ASK = {"source": "Main Warehouse", "target": "Leeds", "lines": [{"item": "Gizmo", "quantity": "10"}]}


def send(qty: str, **more) -> dict:
    return {"source": "Main Warehouse", "target": "Leeds", "request": "REQ-2026-00001",
            "lines": [{"item": "Gizmo", "quantity": qty}], **more}


@pytest.fixture
def asked(engine):
    engine = file_books(engine)
    books = mb.make_books(engine, "move request", items={"@item:gizmo": {"method": "fifo"},
                                                         "@item:widget": {"method": "fifo"}},
                          receipts=[("@item:gizmo", "50", "40.00"), ("@item:widget", "20", "5.00")])
    _, out = mb.play(books, ASK, "request_stock")
    assert out.data["number"] == "REQ-2026-00001"
    return books


def read(books) -> req.Result:
    with books.engine.connect() as conn:
        return req.run_get_request(books.ctx(conn), req.GetStockRequest(request="REQ-2026-00001"))


def test_a_request_is_sent_in_parts_and_never_past_what_is_open(asked):
    card, out = mb.play(asked, send("6"))
    assert mb.lines(card)["Request"] == "REQ-2026-00001"
    assert mb.figures(card, "Gizmo") == ["6", "240.00"]
    assert mb.book_figures(card) == ["240.00", "240.00"]
    assert out.data["number"] == "MV-2026-00001"
    with pytest.raises(Refusal) as caught:
        mb.propose(asked, send("5"))
    assert caught.value.code == "request_exceeded"
    assert caught.value.message == "Only 4 of the 10 Gizmo asked for in REQ-2026-00001 are still open."
    _, out = mb.play(asked, send("4"))
    assert out.data["number"] == "MV-2026-00002"
    answer = read(asked)
    assert answer.data["status"] == "filled"
    assert [(a.what, a.value) for a in answer.amounts] == [("requested", "10"), ("sent", "10")]
    assert mb.held(asked, "@item:gizmo", mb.LEEDS) == ("10", D("400.00"))
    mb.verified(asked)


def test_two_lines_of_one_item_count_together(asked):
    with pytest.raises(Refusal) as caught:
        mb.propose(asked, {**send("6"), "lines": [{"item": "Gizmo", "quantity": "6"}, {"item": "Gizmo",
                                                                                         "quantity": "5"}]})
    assert caught.value.code == "request_exceeded"


def test_warehouses_left_out_are_the_requests(asked):
    card, _ = mb.play(asked, {"request": "REQ-2026-00001", "lines": [{"item": "Gizmo", "quantity": "2"}]})
    assert (mb.lines(card)["From"], mb.lines(card)["To"]) == ("Main Warehouse", "Leeds")
    assert mb.filled(card) == [("date", mb.TODAY), ("source", "Main Warehouse"), ("target", "Leeds")]
    assert mb.held(asked, "@item:gizmo", mb.LEEDS) == ("2", D("80.00"))


def test_other_warehouses_are_refused(asked):
    with pytest.raises(Refusal) as caught:
        mb.propose(asked, send("2", source="Leeds", target="Main Warehouse"))
    assert caught.value.code == "request_warehouses_differ"
    assert caught.value.message == ("REQ-2026-00001 asks for stock from Main Warehouse to Leeds, not from Leeds to "
                                    "Main Warehouse.")


def test_an_item_not_on_the_request_is_refused(asked):
    with pytest.raises(Refusal) as caught:
        mb.propose(asked, {**send("2"), "lines": [{"item": "Widget", "quantity": "2"}]})
    assert caught.value.code == "request_item_unknown"
    assert caught.value.data["choices"] == [{"label": "Gizmo", "ref": "Gizmo"}]


def test_a_cancelled_move_opens_its_quantity_again(asked):
    mb.play(asked, send("6"))
    mb.play(asked, {"document": "MV-2026-00001", "date": mb.TODAY}, "cancel_stock_movement")
    with asked.engine.connect() as conn:
        assert req.open_quantities(asked.ctx(conn), "REQ-2026-00001") == {asked.ids["@item:gizmo"]: D("10")}
    assert read(asked).data["status"] == "open"
    mb.play(asked, send("10"))
    assert read(asked).data["status"] == "filled"
    mb.verified(asked)
