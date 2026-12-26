"""Serial reads through the door: a write-off, cancelled documents, a credit-note return."""
from __future__ import annotations

from erpclaw_core import door
from trace_books import GLASS, MAIN, PUMP, TODAY, add_customer, add_item, amounts_of, invoice, receive, serial, trace
from trace_books import trace_books as trace_books  # the shared books fixture
from trace_books import write_off

WAYNE = "Wayne Enterprises"


def _pump(eng, owner):
    add_item(eng, owner, PUMP, "250.00", serial_tracked=True)


def test_serial_written_off_and_still_on_hand(trace_books):
    eng, owner = trace_books
    _pump(eng, owner)
    goods = receive(eng, owner, [{"item": PUMP, "quantity": "3", "rate": "180.00",
                                  "first_serial": "P-101", "serial_count": 3}])
    gone = write_off(eng, owner, item=PUMP, quantity="1", warehouse=MAIN, serial="P-102")
    gr, sw = goods["data"]["number"], gone["data"]["number"]
    out = serial(eng, owner, serial="P-102")
    assert out["data"] == {"serial": "P-102", "item": PUMP, "status": "written_off", "warehouse": MAIN}
    assert amounts_of(out) == [("in", gr, "1"), ("out", sw, "1")]
    assert "written off from Main Warehouse" in out["text"]
    kept = serial(eng, owner, serial="P-101")
    assert kept["data"] == {"serial": "P-101", "item": PUMP, "status": "on_hand", "warehouse": MAIN}
    assert amounts_of(kept) == [("in", gr, "1")]


def test_cancelled_documents_leave_the_trace_and_free_the_serial(trace_books):
    eng, owner = trace_books
    add_item(eng, owner, GLASS, "8.00", lot_tracked=True, lot_required_on="receipt")
    _pump(eng, owner)
    add_customer(eng, owner, WAYNE)
    goods = receive(eng, owner, [{"item": GLASS, "quantity": "100", "rate": "5.00",
                                  "lot": "A-77", "expiry": "2027-06-30"}])
    serials = receive(eng, owner, [{"item": PUMP, "quantity": "3", "rate": "180.00",
                                    "first_serial": "P-101", "serial_count": 3}])
    sale = invoice(eng, owner, WAYNE, [{"item": GLASS, "quantity": "30", "rate": "8.00"}])
    gone = write_off(eng, owner, item=PUMP, quantity="1", warehouse=MAIN, serial="P-102")
    card = door.act(eng, "cancel_invoice", {"invoice": sale["data"]["number"]}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(eng, "cancel_stock_movement", {"document": gone["data"]["number"], "date": TODAY}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    out = trace(eng, owner, lot="A-77")
    assert out["data"] == {"lot": "A-77", "item": GLASS, "balance": "100"}
    assert amounts_of(out) == [("in", f"{goods['data']['number']} in", "100")]
    back = serial(eng, owner, serial="P-102")
    assert back["data"] == {"serial": "P-102", "item": PUMP, "status": "on_hand", "warehouse": MAIN}
    assert amounts_of(back) == [("in", serials["data"]["number"], "1")]


def test_credit_note_return_comes_back_into_the_lot(trace_books):
    eng, owner = trace_books
    add_item(eng, owner, GLASS, "8.00", lot_tracked=True, lot_required_on="receipt")
    add_customer(eng, owner, WAYNE)
    goods = receive(eng, owner, [{"item": GLASS, "quantity": "100", "rate": "5.00",
                                  "lot": "A-77", "expiry": "2027-06-30"}])
    sale = invoice(eng, owner, WAYNE, [{"item": GLASS, "quantity": "30", "rate": "8.00"}])
    card = door.act(eng, "create_credit_note", {
        "invoice": sale["data"]["number"], "items": [{"item": GLASS, "quantity": "10"}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    note = posted["data"]["number"]
    out = trace(eng, owner, lot="A-77")
    assert out["data"] == {"lot": "A-77", "item": GLASS, "balance": "80"}
    assert amounts_of(out) == [("in", f"{goods['data']['number']} in", "100"),
                               ("out", f"{sale['data']['number']} out", "30"),
                               ("in", f"{note} in", "10")]


def test_serial_answer_passes_the_check_of_its_contract(trace_books):
    """The read's own answer, as the door would check it: each move's quantity in the text, in order."""
    from erpclaw_core.common import company_ctx
    from erpclaw_core.contracts import check_answer
    from erpclaw_stock import traces

    eng, owner = trace_books
    _pump(eng, owner)
    goods = receive(eng, owner, [{"item": PUMP, "quantity": "2", "rate": "180.00",
                                  "first_serial": "P-201", "serial_count": 2}])
    gone = write_off(eng, owner, item=PUMP, quantity="1", warehouse=MAIN, serial="P-202")
    with eng.connect() as conn:
        answer = traces.run_get_serial(company_ctx(conn), traces.GetSerial(serial="P-202"))
    crossed = check_answer(traces.GET_SERIAL, answer)
    assert [(a["what"], a["of"], a["value"]) for a in crossed] == [
        ("in", goods["data"]["number"], "1"), ("out", gone["data"]["number"], "1")]
