"""A counter return of goods sold from two lots goes back to those lots.

The till hands the lot and serial of a returned item to the credit note, so the credit note's split by lot is the
till's: everything comes back one part for each lot, a part with a lot goes to that lot, a part with no lot named is
a question while two lots have a rest, and a lot that has too little says what each lot can give back."""
import json

from erpclaw_core import models
from erpclaw_core.common import company_ctx
from erpclaw_stock import service as stock
from tests.pos.scenarios import Counter

from sqlalchemy import select


def _till_with_two_lots(engine) -> tuple[Counter, dict]:
    c = Counter(engine).start()
    c.play("add_supplier", name="Pottery Works")
    c.play("add_warehouse", name="Main")
    c.play("add_item", name="Mug", price="10.00", kind="stock", unit="each", warehouse="Main",
           valuation_method="fifo", lot_tracked=True, lot_required_on="receipt")
    for lot, expiry, qty in (("LH-2609", "2027-03-31", "10"), ("LH-2611", "2027-06-30", "10")):
        c.play("record_goods_received", warehouse="Shop Front", supplier="Pottery Works", settlement="still_owed",
               lines=[{"item": "Mug", "quantity": qty, "rate": "4.00", "lot": lot, "expiry": expiry}])
    # 15 mugs leave: 10 from LH-2609, which expires first, and 5 from LH-2611
    sale = c.approve(c.sale(cash_tendered="200.00", lines=[dict(item="Mug", quantity="15", rate="10")]))["data"]
    return c, sale


def _came_back(engine) -> dict[str, str]:
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        e = stock.t.entry
        rows = conn.execute(select(e.c.qty, e.c.lot_id).where(e.c.voucher_type == "sales_credit_note",
                                                             e.c.direction == "in")).all()
        out: dict[str, str] = {}
        for qty, lot_id in rows:
            number = stock.lotmod.lot_number(ctx, lot_id) if lot_id else "no lot"
            out[number] = str(int(qty) + int(out.get(number, "0")))
        return out


def test_a_counter_return_of_everything_goes_back_lot_by_lot(engine):
    c, sale = _till_with_two_lots(engine)
    card = c.act("return_counter_sale", sale=sale["number"], items=[dict(item="Mug", quantity="15")], tender="cash")
    assert card["kind"] == "card", card
    shown = json.dumps(card)
    assert "LH-2609" in shown and "LH-2611" in shown
    c.approve(card)
    assert _came_back(engine) == {"LH-2609": "10", "LH-2611": "5"}


def test_a_counter_return_names_a_lot_or_is_asked_for_one(engine):
    c, sale = _till_with_two_lots(engine)
    asked = c.act("return_counter_sale", sale=sale["number"], items=[dict(item="Mug", quantity="2")], tender="cash")
    assert asked["code"] == "lot_required", asked
    assert "Lot LH-2609 (10 can come back)" in json.dumps(asked)
    too_many = c.act("return_counter_sale", sale=sale["number"],
                     items=[dict(item="Mug", quantity="6", lot="LH-2611")], tender="cash")
    assert too_many["code"] == "return_exceeds_lot", too_many
    card = c.act("return_counter_sale", sale=sale["number"],
                 items=[dict(item="Mug", quantity="2", lot="LH-2611")], tender="cash")
    assert card["kind"] == "card", card
    c.approve(card)
    assert _came_back(engine) == {"LH-2611": "2"}
