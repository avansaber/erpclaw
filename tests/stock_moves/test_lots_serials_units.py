"""A move keeps its lots and serials, and takes a line's quantity in the line's unit."""
from datetime import date
from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal
from erpclaw_stock import lots, serials

import move_books as mb
from conftest import file_books


D = Decimal


@pytest.fixture
def jars(engine):
    engine = file_books(engine)
    books = mb.make_books(engine, "move lots", items={"@item:glass_jar": {"method": "fifo"},
                                                      "@item:widget": {"method": "fifo"}},
                          receipts=[("@item:widget", "10", "5.00")])
    mb.mark(books, "@item:glass_jar", lot_tracked=True)
    mb.receive_in(books, "@item:glass_jar", "5", "8.00", lot="A-1", expiry=date(2027, 1, 31))
    mb.receive_in(books, "@item:glass_jar", "5", "9.00", lot="B-1", expiry=date(2026, 12, 31))
    return books


def lots_at(books, warehouse) -> dict[str, tuple[str, Decimal]]:
    with books.engine.connect() as conn:
        return {h.number: (mb.fmt_qty(h.qty), h.value) for h in lots.lots_on_hand(
            books.ctx(conn), books.ids["@item:glass_jar"], books.ids[warehouse])}


def move(books, **line) -> dict:
    return {"source": "Main Warehouse", "target": "Leeds", "lines": [line]}


def test_lots_go_by_first_expiry_and_arrive_as_they_left(jars):
    card, _ = mb.play(jars, move(jars, item="Glass Jar", quantity="7"))
    assert mb.figures(card, "Glass Jar") == ["7", "61.00"]
    lines = mb.lines(card)
    assert lines["Lot B-1"] == "5 unit from lot B-1, expiring 31 Dec 2026"
    assert lines["Lot A-1"] == "2 unit from lot A-1, expiring 31 Jan 2027"
    assert mb.figures(card, "Lot B-1") == ["5"] and mb.figures(card, "Lot A-1") == ["2"]
    assert lots_at(jars, mb.LEEDS) == {"B-1": ("5", D("45.00")), "A-1": ("2", D("16.00"))}
    assert lots_at(jars, mb.MAIN) == {"A-1": ("3", D("24.00"))}
    mb.verified(jars)


def test_a_named_lot_moves_and_its_note_names_it(jars):
    from erpclaw_stock import move_note

    mb.play(jars, move(jars, item="Glass Jar", quantity="2", lot="a-1"))
    assert lots_at(jars, mb.LEEDS) == {"A-1": ("2", D("16.00"))}
    with jars.engine.connect() as conn:
        model = move_note.move_note_model(jars.ctx(conn), move_note.MoveNumber(number="MV-2026-00001"))
    assert model["table"]["rows"] == [{"item": "Glass Jar", "lot": "A-1", "serial": "", "quantity": "2",
                                       "unit": "unit"}]
    mb.verified(jars)


@pytest.mark.parametrize("line, code", [({"item": "Glass Jar", "quantity": "1", "lot": "Z-9"}, "lot_unknown"),
                                        ({"item": "Glass Jar", "quantity": "6", "lot": "A-1"}, "lot_short"),
                                        ({"item": "Widget", "quantity": "1", "lot": "A-1"}, "lot_not_tracked")])
def test_lot_refusals(jars, line, code):
    with pytest.raises(Refusal) as caught:
        mb.propose(jars, move(jars, **line))
    assert caught.value.code == code


@pytest.fixture
def pumps(engine):
    engine = file_books(engine)
    books = mb.make_books(engine, "move serials", items={"@item:pump": {"method": "fifo"}})
    mb.mark(books, "@item:pump", serial_tracked=True)
    mb.receive_in(books, "@item:pump", "3", "180.00", first_serial="P-101", serial_count="3")
    return books


def test_a_serial_moves_as_one_unit_and_stays_on_hand_at_the_target(pumps):
    card, _ = mb.play(pumps, move(pumps, item="Pump", quantity="1", serial="P-102"))
    assert mb.figures(card, "Pump") == ["1", "180.00"]
    assert mb.lines(card)["Serial P-102"] == "P-102"
    with pumps.engine.connect() as conn:
        ctx = pumps.ctx(conn)
        state = serials.status(ctx, "P-102", pumps.ids["@item:pump"])
        assert (state["status"], state["warehouse_id"]) == ("on_hand", pumps.ids[mb.LEEDS])
        assert serials.status(ctx, "P-101", pumps.ids["@item:pump"])["warehouse_id"] == pumps.ids[mb.MAIN]
    assert mb.held(pumps, "@item:pump", mb.LEEDS) == ("1", D("180.00"))
    with pytest.raises(Refusal) as caught:
        mb.propose(pumps, move(pumps, item="Pump", quantity="1", serial="P-102"))
    assert caught.value.code == "serial_not_on_hand"
    mb.verified(pumps)


def test_a_cancelled_serial_move_puts_the_unit_back(pumps):
    mb.play(pumps, move(pumps, item="Pump", quantity="1", serial="P-103"))
    mb.play(pumps, {"document": "MV-2026-00001", "date": mb.TODAY}, "cancel_stock_movement")
    with pumps.engine.connect() as conn:
        state = serials.status(pumps.ctx(conn), "P-103", pumps.ids["@item:pump"])
    assert (state["status"], state["warehouse_id"]) == ("on_hand", pumps.ids[mb.MAIN])
    mb.verified(pumps)


def test_a_line_in_another_unit_moves_its_stock_quantity(engine):
    books = mb.make_books(engine, "move units", receipts=[("@item:widget", "100", "12.00")])
    mb.play(books, {"name": "box", "category": "unit", "factor": "10"}, "add_unit")
    card, out = mb.play(books, move(books, item="Widget", quantity="3", unit="box"))
    lines = mb.lines(card)
    assert lines["Widget"] == "3 box from Main Warehouse to Leeds at book cost (FIFO): 360.00 USD"
    assert lines["Unit"] == "3 box = 30 unit"
    assert mb.figures(card, "Widget") == ["3", "360.00"]
    assert mb.figures(card, "Unit") == ["3", "30"]
    assert out.text == "Moved stock MV-2026-00001: 360.00 USD at book cost."
    assert mb.held(books, "@item:widget", mb.LEEDS) == ("30", D("360.00"))
    mb.verified(books)
