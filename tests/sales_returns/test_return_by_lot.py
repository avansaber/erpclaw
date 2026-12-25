"""Goods come back to the lots they left from: a credit note and a sales return split what comes back by lot.

An invoice sells 25 jars from two lots (20 from LH-2609, which expires first, then 5 from LH-2611). Everything that
is left comes back one part for each lot; some goods with no lot named is a question while two lots have a rest;
a named lot takes what it can and a lot with too little says what each lot can give back."""
from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select, text

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "stock_lots"))

from lot_support import ctx_of, make_books, receive_lot, setup_schema  # noqa: E402

from erpclaw_core import approvals  # noqa: E402
from erpclaw_core.common import Refusal  # noqa: E402
from erpclaw_core.plugins import REGISTRY  # noqa: E402
from erpclaw_sales import tables as t  # noqa: E402
from erpclaw_stock import service as stock  # noqa: E402
from erpclaw_stock import tables as st  # noqa: E402

D = Decimal


def _run(books, contract: str, **args):
    card = approvals.propose(books["engine"], REGISTRY.contracts[contract], args, company_id=books["company"])
    if card.status != "card":
        return card, card
    return card, approvals.approve(books["engine"], card.approval_id, card.digest)


def _refused(books, contract: str, **args) -> Refusal:
    with pytest.raises(Refusal) as caught:
        approvals.propose(books["engine"], REGISTRY.contracts[contract], args, company_id=books["company"])
    return caught.value


@pytest.fixture
def sold(engine, monkeypatch):
    """Twenty jars in lot LH-2609 at 5.00 (expires first) and ten in LH-2611 at 6.00; 25 sold on one invoice."""
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    setup_schema(engine)
    books = make_books(engine)
    _, made = _run(books, "add_customer", name="Hooli")
    assert made.status == "committed", made.text
    receive_lot(books, books["jars"], "20", "5.00", lot="LH-2609", expiry="2027-03-31")
    receive_lot(books, books["jars"], "10", "6.00", lot="LH-2611", expiry="2027-06-30")
    _, inv = _run(books, "create_invoice", customer="Hooli", items=[{"item": "Glass Jar", "quantity": "25"}])
    assert inv.status == "committed", inv.text
    books["invoice"] = inv.data["number"]
    return books


def _receive_serials(books, item, count, rate, first):
    """A receipt of serial numbers, first, first + 1, and so on."""
    from erpclaw_core import ledger
    from erpclaw_stock.service import Trusted

    trusted = Trusted("the return tests' serial receipt")
    voucher = "gr-serials"
    with books["engine"].begin() as conn:
        ctx = ctx_of(conn, books)
        out = stock.receive_in(ctx, "purchase_receipt", voucher, date(2026, 11, 15), [
            {"item": item, "warehouse": books["warehouse"], "qty": count, "rate": rate, "first_serial": first,
             "serial_count": count}], trusted=trusted)
        ledger.post(ctx, date(2026, 11, 15), "purchase_receipt", voucher, [
            ledger.Line(x["account"], debit=D(x["debit"]), credit=D(x["credit"])) for x in out["ledger_lines"]] + [
            ledger.Line(ledger.account_by_type(ctx, "stock_received_not_billed")["id"],
                        credit=sum((D(x["debit"]) - D(x["credit"]) for x in out["ledger_lines"]), D(0)))])
        trusted.verify(ctx)


def _by_lot(books, voucher_type: str) -> dict[str, Decimal]:
    """What the stock entries of the documents of one type brought back, by lot number."""
    with books["engine"].connect() as conn:
        ctx = ctx_of(conn, books)
        e = st.entry
        rows = conn.execute(select(e.c.id, e.c.qty, e.c.value, e.c.lot_id).where(
            e.c.company_id == books["company"], e.c.voucher_type == voucher_type, e.c.direction == "in")).all()
        out: dict[str, Decimal] = {}
        for r in rows:
            out[stock.lotmod.lot_number(ctx, r.lot_id)] = out.get(stock.lotmod.lot_number(ctx, r.lot_id), D(0)) + D(r.qty)
        return out


def _lot_rows(books) -> list[tuple[str, str]]:
    with books["engine"].connect() as conn:
        rows = conn.execute(select(t.credit_note_return.c.quantity, t.credit_note_return.c.cost,
                                   t.credit_note_return.c.stock_entry_id).where(
            t.credit_note_return.c.company_id == books["company"])).all()
    return sorted((format(D(r.quantity).normalize(), "f"), str(r.cost)) for r in rows)


def _verify(books) -> None:
    with books["engine"].connect() as conn:
        assert stock.verify_stock(ctx_of(conn, books)) == []


def test_everything_comes_back_one_part_for_each_lot(sold):
    card, out = _run(sold, "create_credit_note", invoice=sold["invoice"], everything=True)
    assert out.status == "committed", out.text
    lines = [tuple(line) for line in card.card["lines"]]
    assert ("Lot LH-2609, expires 31 Mar 2027", "20 each") in lines, lines  # one line for each lot
    assert ("Lot LH-2611, expires 30 Jun 2027", "5 each") in lines, lines
    assert _by_lot(sold, "sales_credit_note") == {"LH-2609": D(20), "LH-2611": D(5)}
    assert _lot_rows(sold) == [("20", "100.00"), ("5", "30.00")]
    _verify(sold)


def test_a_part_with_a_lot_goes_back_into_that_lot(sold):
    card, out = _run(sold, "create_credit_note", invoice=sold["invoice"],
                     items=[{"item": "Glass Jar", "quantity": "3", "lot": "LH-2611"}])
    assert out.status == "committed", out.text
    assert [label for label, _ in card.card["lines"]].count("Lot LH-2611, expires 30 Jun 2027") == 1
    assert _by_lot(sold, "sales_credit_note") == {"LH-2611": D(3)}
    assert _lot_rows(sold) == [("3", "18.00")]
    _verify(sold)


def test_a_part_with_no_lot_named_is_a_question_while_two_lots_have_a_rest(sold):
    refused = _refused(sold, "create_credit_note", invoice=sold["invoice"],
                       items=[{"item": "Glass Jar", "quantity": "3"}])
    assert refused.code == "lot_required"
    assert [c["label"] for c in refused.data["choices"]] == [
        "Lot LH-2609 (20 can come back)", "Lot LH-2611 (5 can come back)"]
    assert [c["ref"] for c in refused.data["choices"]] == ["LH-2609", "LH-2611"]
    # the answer is the lot that was chosen
    _, out = _run(sold, "create_credit_note", invoice=sold["invoice"],
                  items=[{"item": "Glass Jar", "quantity": "3", "lot": refused.data["choices"][0]["ref"]}])
    assert out.status == "committed", out.text
    assert _by_lot(sold, "sales_credit_note") == {"LH-2609": D(3)}


def test_one_lot_with_a_rest_takes_a_part_without_a_question(sold):
    _, first = _run(sold, "create_credit_note", invoice=sold["invoice"],
                    items=[{"item": "Glass Jar", "quantity": "5", "lot": "LH-2611"}])
    assert first.status == "committed", first.text
    _, out = _run(sold, "create_credit_note", invoice=sold["invoice"], items=[{"item": "Glass Jar", "quantity": "4"}])
    assert out.status == "committed", out.text
    assert _by_lot(sold, "sales_credit_note") == {"LH-2611": D(5), "LH-2609": D(4)}
    _verify(sold)


def test_more_than_the_lot_has_gives_the_rest_of_each_lot(sold):
    refused = _refused(sold, "create_credit_note", invoice=sold["invoice"],
                       items=[{"item": "Glass Jar", "quantity": "8", "lot": "LH-2611"}])
    assert refused.code == "return_exceeds_lot"
    assert refused.message == ("Lot LH-2611 of Glass Jar has 5 that can come back, less than 8. "
                               "Can come back: Lot LH-2609 (20 can come back); Lot LH-2611 (5 can come back).")
    named = _refused(sold, "create_credit_note", invoice=sold["invoice"],
                     items=[{"item": "Glass Jar", "quantity": "1", "lot": "LH-9999"}])
    assert named.code == "lot_not_on_line"
    assert _by_lot(sold, "sales_credit_note") == {}


def test_two_asks_in_one_note_do_not_take_one_lot_twice(sold):
    over = _refused(sold, "create_credit_note", invoice=sold["invoice"],
                    items=[{"item": "Glass Jar", "quantity": "4", "lot": "LH-2611"},
                           {"item": "Glass Jar", "quantity": "3", "lot": "LH-2611"}])
    assert over.code == "return_exceeds_lot"
    assert "has 1 that can come back, less than 3" in over.message
    _, out = _run(sold, "create_credit_note", invoice=sold["invoice"],
                  items=[{"item": "Glass Jar", "quantity": "2", "lot": "LH-2611"},
                         {"item": "Glass Jar", "quantity": "3", "lot": "LH-2611"}])
    assert out.status == "committed", out.text
    assert _by_lot(sold, "sales_credit_note") == {"LH-2611": D(5)}
    assert _lot_rows(sold) == [("2", "12.00"), ("3", "18.00")]
    _verify(sold)


def test_a_sales_return_goes_back_by_lot_too(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    setup_schema(engine)
    books = make_books(engine)
    _, made = _run(books, "add_customer", name="Hooli")
    assert made.status == "committed", made.text
    receive_lot(books, books["jars"], "20", "5.00", lot="LH-2609", expiry="2027-03-31")
    receive_lot(books, books["jars"], "10", "6.00", lot="LH-2611", expiry="2027-06-30")
    _, so = _run(books, "create_sales_order", customer="Hooli",
                 items=[{"item": "Glass Jar", "quantity": "25"}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    _, dl = _run(books, "deliver_order", order=so.data["number"])
    assert dl.status == "committed", dl.text
    note = dl.data["number"]
    # some, no lot named: the question
    refused = _refused(books, "record_sales_return", delivery=note, items=[{"item": "Glass Jar", "quantity": "3"}])
    assert refused.code == "lot_required"
    assert [c["label"] for c in refused.data["choices"]] == [
        "Lot LH-2609 (20 can come back)", "Lot LH-2611 (5 can come back)"]
    # more than the lot has
    over = _refused(books, "record_sales_return", delivery=note,
                    items=[{"item": "Glass Jar", "quantity": "8", "lot": "LH-2611"}])
    assert over.code == "return_exceeds_lot"
    # a part with a lot
    _, part = _run(books, "record_sales_return", delivery=note,
                   items=[{"item": "Glass Jar", "quantity": "2", "lot": "LH-2611"}])
    assert part.status == "committed", part.text
    assert _by_lot(books, "sales_return") == {"LH-2611": D(2)}
    # everything that is left: one part for each lot
    card, rest = _run(books, "record_sales_return", delivery=note, everything=True)
    assert rest.status == "committed", rest.text
    assert _by_lot(books, "sales_return") == {"LH-2611": D(5), "LH-2609": D(20)}
    labels = [label for label, _ in card.card["lines"]]
    assert labels.count("Lot LH-2609, expires 31 Mar 2027") == 1 and labels.count("Lot LH-2611, expires 30 Jun 2027") == 1
    with books["engine"].connect() as conn:
        assert stock.verify_stock(ctx_of(conn, books)) == []


def test_goods_that_left_with_no_lot_come_back_by_the_fixed_choice(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    setup_schema(engine)
    books = make_books(engine)
    widgets = books["widgets"]
    _, made = _run(books, "add_customer", name="Hooli")
    assert made.status == "committed", made.text
    receive_lot(books, widgets, "4", "7.00")  # received before the item was tracked by lot: no lot
    with books["engine"].begin() as conn:
        conn.execute(text("UPDATE item SET lot_tracked = true, lot_required_on = 'receipt' "
                          "WHERE company_id = :c AND id = :i").bindparams(c=books["company"], i=widgets))
    receive_lot(books, widgets, "10", "5.00", lot="LH-2609", expiry="2027-03-31")
    _, inv = _run(books, "create_invoice", customer="Hooli", items=[{"item": "Widget", "quantity": "12"}])
    assert inv.status == "committed", inv.text
    refused = _refused(books, "create_credit_note", invoice=inv.data["number"],
                       items=[{"item": "Widget", "quantity": "1"}])
    assert refused.code == "lot_required"
    assert [(c["label"], c["ref"]) for c in refused.data["choices"]] == [
        ("Lot LH-2609 (10 can come back)", "LH-2609"), ("No lot (2 can come back)", "no lot")]
    card, out = _run(books, "create_credit_note", invoice=inv.data["number"],
                     items=[{"item": "Widget", "quantity": "1", "lot": refused.data["choices"][1]["ref"]}])
    assert out.status == "committed", out.text
    assert _lot_rows(books) == [("1", "7.00")]  # the cost of the goods that had no lot
    _verify(books)


def test_a_line_with_one_serial_comes_back_without_naming_it(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    setup_schema(engine)
    books = make_books(engine)
    widgets = books["widgets"]
    _, made = _run(books, "add_customer", name="Hooli")
    assert made.status == "committed", made.text
    with books["engine"].begin() as conn:
        conn.execute(text("UPDATE item SET serial_tracked = true WHERE company_id = :c AND id = :i").bindparams(
            c=books["company"], i=widgets))
    _receive_serials(books, widgets, "3", "7.00", "W-101")
    _, inv = _run(books, "create_invoice", customer="Hooli",
                  items=[{"item": "Widget", "quantity": "1", "serial": "W-102"}])
    assert inv.status == "committed", inv.text
    card, out = _run(books, "create_credit_note", invoice=inv.data["number"], everything=True)
    assert out.status == "committed", out.text
    assert any("W-102" in str(value) for _, value in card.card["lines"]), card.card["lines"]
    _verify(books)


def test_a_serial_named_on_goods_that_moved_lots_is_refused(sold):
    for item in ({"item": "Glass Jar", "quantity": "25", "serial": "S-1"},
                 {"item": "Glass Jar", "quantity": "3", "lot": "LH-2611", "serial": "S-1"}):
        refused = _refused(sold, "create_credit_note", invoice=sold["invoice"], items=[item])
        assert refused.code == "serial_not_tracked", refused.message
    assert _by_lot(sold, "sales_credit_note") == {}


def test_a_lot_named_on_goods_that_moved_serials_is_refused(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    setup_schema(engine)
    books = make_books(engine)
    widgets = books["widgets"]
    _, made = _run(books, "add_customer", name="Hooli")
    assert made.status == "committed", made.text
    with books["engine"].begin() as conn:
        conn.execute(text("UPDATE item SET serial_tracked = true WHERE company_id = :c AND id = :i").bindparams(
            c=books["company"], i=widgets))
    _receive_serials(books, widgets, "3", "7.00", "W-101")
    _, inv = _run(books, "create_invoice", customer="Hooli",
                  items=[{"item": "Widget", "quantity": "1", "serial": "W-102"}])
    assert inv.status == "committed", inv.text
    for item in ({"item": "Widget", "quantity": "1", "lot": "LH-1"},
                 {"item": "Widget", "quantity": "1", "lot": "LH-1", "serial": "W-102"}):
        refused = _refused(books, "create_credit_note", invoice=inv.data["number"], items=[item])
        assert refused.code == "lot_not_tracked", refused.message
    _verify(books)


def test_no_lot_on_goods_that_moved_no_lot_costs_the_same_on_the_card_and_in_the_books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    setup_schema(engine)
    books = make_books(engine)
    _, made = _run(books, "add_customer", name="Hooli")
    assert made.status == "committed", made.text
    receive_lot(books, books["widgets"], "1", "3.34")
    receive_lot(books, books["widgets"], "2", "3.33")
    _, inv = _run(books, "create_invoice", customer="Hooli", items=[{"item": "Widget", "quantity": "3"}])
    assert inv.status == "committed", inv.text
    card, out = _run(books, "create_credit_note", invoice=inv.data["number"],
                     items=[{"item": "Widget", "quantity": "1"}, {"item": "Widget", "quantity": "1", "lot": "no lot"}])
    assert out.status == "committed", out.text
    back = [value for label, value in card.card["lines"] if label.startswith("Back into stock")]
    posted = [cost for _, cost in _lot_rows(books)]
    assert sorted(posted) == ["3.33", "3.34"], posted
    assert sorted(v.rsplit(" at ", 1)[-1] for v in back) == posted, (back, posted)
    _verify(books)


def _receive_lot_serial(books, item, first, lot):
    """A receipt of one serial number in one lot."""
    from erpclaw_core import ledger
    from erpclaw_stock.service import Trusted

    trusted = Trusted("the return tests' lot and serial receipt")
    voucher = f"gr-{first}"
    with books["engine"].begin() as conn:
        ctx = ctx_of(conn, books)
        out = stock.receive_in(ctx, "purchase_receipt", voucher, date(2026, 11, 15), [
            {"item": item, "warehouse": books["warehouse"], "qty": "1", "rate": "7.00", "first_serial": first,
             "serial_count": "1", "lot": lot, "expiry": "2027-03-31"}], trusted=trusted)
        ledger.post(ctx, date(2026, 11, 15), "purchase_receipt", voucher, [
            ledger.Line(x["account"], debit=D(x["debit"]), credit=D(x["credit"])) for x in out["ledger_lines"]] + [
            ledger.Line(ledger.account_by_type(ctx, "stock_received_not_billed")["id"],
                        credit=sum((D(x["debit"]) - D(x["credit"]) for x in out["ledger_lines"]), D(0)))])
        trusted.verify(ctx)


def test_a_lot_and_a_serial_that_did_not_leave_together_are_refused(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    setup_schema(engine)
    books = make_books(engine)
    widgets = books["widgets"]
    _, made = _run(books, "add_customer", name="Hooli")
    assert made.status == "committed", made.text
    with books["engine"].begin() as conn:
        conn.execute(text("UPDATE item SET serial_tracked = true, lot_tracked = true WHERE company_id = :c AND id = :i")
                     .bindparams(c=books["company"], i=widgets))
    _receive_lot_serial(books, widgets, "W-101", "LA")
    _receive_lot_serial(books, widgets, "W-201", "LB")
    _, order = _run(books, "create_sales_order", customer="Hooli", items=[{"item": "Widget", "quantity": "2"}],
                    delivery_date="2026-11-20")
    assert order.status == "committed", order.text
    for serial in ("W-101", "W-201"):  # two deliveries on one order line
        _, sent = _run(books, "deliver_order", order=order.data["number"],
                       items=[{"item": "Widget", "quantity": "1", "serial": serial}])
        assert sent.status == "committed", sent.text
    _, inv = _run(books, "create_invoice", customer="Hooli", order=order.data["number"])
    assert inv.status == "committed", inv.text
    for lot, serial in (("LA", "W-201"), ("LB", "W-101"), ("no lot", "W-101")):
        refused = _refused(books, "create_credit_note", invoice=inv.data["number"],
                           items=[{"item": "Widget", "quantity": "1", "lot": lot, "serial": serial}])
        assert refused.code == "lot_not_on_line", (lot, serial, refused.message)
    assert _by_lot(books, "sales_credit_note") == {}
    card, out = _run(books, "create_credit_note", invoice=inv.data["number"],
                     items=[{"item": "Widget", "quantity": "1", "lot": "LB", "serial": "W-201"}])
    assert out.status == "committed", out.text
    assert _by_lot(books, "sales_credit_note") == {"LB": D(1)}
    _verify(books)


def test_a_lot_named_with_a_serial_on_goods_that_moved_no_lot_is_refused(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    setup_schema(engine)
    books = make_books(engine)
    widgets = books["widgets"]
    _, made = _run(books, "add_customer", name="Hooli")
    assert made.status == "committed", made.text
    with books["engine"].begin() as conn:
        conn.execute(text("UPDATE item SET serial_tracked = true WHERE company_id = :c AND id = :i")
                     .bindparams(c=books["company"], i=widgets))
    _receive_serials(books, widgets, "2", "7.00", "W-101")
    _, inv = _run(books, "create_invoice", customer="Hooli", items=[
        {"item": "Widget", "quantity": "1", "serial": "W-101"}])
    assert inv.status == "committed", inv.text
    with books["engine"].begin() as conn:  # the item is marked for lots only after the goods moved without one
        conn.execute(text("UPDATE item SET lot_tracked = true WHERE company_id = :c AND id = :i")
                     .bindparams(c=books["company"], i=widgets))
    refused = _refused(books, "create_credit_note", invoice=inv.data["number"],
                       items=[{"item": "Widget", "quantity": "1", "lot": "LH-9", "serial": "W-101"}])
    assert refused.code == "lot_not_on_line", refused.message
    assert "it left from no lot" in refused.message, refused.message
    assert _by_lot(books, "sales_credit_note") == {}

