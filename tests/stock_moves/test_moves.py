"""Moving stock between warehouses at the source's book cost: the card, the posting, both heads, and the total
stock value that does not change."""
from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal

import move_books as mb

D = Decimal
WIDGETS = {"source": "Main Warehouse", "target": "Leeds", "lines": [{"item": "Widget", "quantity": "30"}]}


def test_a_move_carries_its_book_cost_and_the_total_stays(engine):
    books = mb.make_books(engine, "move widgets", receipts=[("@item:widget", "100", "12.00")])
    inv = mb.account_number(books, "@acct:inv")
    card, out = mb.play(books, WIDGETS)
    assert card.card["title"] == "Move stock"
    lines = mb.lines(card)
    assert (lines["Date"], lines["From"], lines["To"]) == ("26 Oct 2026", "Main Warehouse", "Leeds")
    assert "Request" not in lines
    assert lines["Widget"] == "30 unit from Main Warehouse to Leeds at book cost (FIFO): 360.00 USD"
    assert lines["Total"] == "360.00 USD"
    assert mb.figures(card, "Widget") == ["30", "360.00"]
    assert mb.figures(card, "Total") == ["360.00"]
    assert mb.book_figures(card) == ["360.00", "360.00"]
    assert card.card["books"][0].startswith(f"{inv} ") and card.card["books"][0].endswith(": debit 360.00 USD")
    assert card.card["books"][1].startswith(f"{inv} ") and card.card["books"][1].endswith(": credit 360.00 USD")
    assert mb.filled(card) == [("date", mb.TODAY)]
    assert card.card["needs"]["amount"] == "360.00"
    assert out.text == "Moved stock MV-2026-00001: 360.00 USD at book cost."
    assert set(out.data) == {"voucher_type", "voucher_id", "number", "posting_date"}
    assert (out.data["voucher_type"], out.data["number"], out.data["posting_date"]) == (
        "stock_move", "MV-2026-00001", mb.TODAY)
    assert mb.held(books, "@item:widget", mb.MAIN) == ("70", D("840.00"))
    assert mb.held(books, "@item:widget", mb.LEEDS) == ("30", D("360.00"))
    assert mb.held(books, "@item:widget", mb.MAIN)[1] + mb.held(books, "@item:widget", mb.LEEDS)[1] == D("1200.00")
    assert mb.posted(books, "MV-2026-00001") == [(inv, "debit", D("360.00")), (inv, "credit", D("360.00"))]
    mb.verified(books)


def test_fifo_takes_the_older_cost_first_and_the_target_holds_one_layer(engine):
    from sqlalchemy import select

    from erpclaw_stock import tables as t

    books = mb.make_books(engine, "move fifo", receipts=[("@item:widget", "10", "10.00"),
                                                          ("@item:widget", "10", "12.00")])
    card, _ = mb.play(books, {**WIDGETS, "lines": [{"item": "Widget", "quantity": "15"}]})
    assert mb.figures(card, "Widget") == ["15", "160.00"]
    assert mb.held(books, "@item:widget", mb.MAIN) == ("5", D("60.00"))
    assert mb.held(books, "@item:widget", mb.LEEDS) == ("15", D("160.00"))
    with engine.connect() as conn:
        layers = conn.execute(select(t.layer.c.qty, t.layer.c.value).where(
            t.layer.c.company_id == books.company, t.layer.c.warehouse_id == books.ids[mb.LEEDS])).all()
    assert [(D(q), D(v)) for q, v in layers] == [(D("15"), D("160.00"))]
    mb.verified(books)


def test_moving_average_moves_at_the_average(engine):
    books = mb.make_books(engine, "move average", items={"@item:widget": {"method": "moving_average"}},
                          receipts=[("@item:widget", "10", "10.00"), ("@item:widget", "10", "12.00")])
    card, out = mb.play(books, {**WIDGETS, "lines": [{"item": "Widget", "quantity": "5"}]})
    assert mb.lines(card)["Widget"] == "5 unit from Main Warehouse to Leeds at book cost (moving average): 55.00 USD"
    assert out.text == "Moved stock MV-2026-00001: 55.00 USD at book cost."
    assert mb.held(books, "@item:widget", mb.MAIN) == ("15", D("165.00"))
    assert mb.held(books, "@item:widget", mb.LEEDS) == ("5", D("55.00"))
    mb.verified(books)


def test_two_inventory_accounts_debit_the_target_and_credit_the_source(engine):
    books = mb.make_books(engine, "move two accounts", receipts=[("@item:widget", "100", "12.00")],
                          leeds_account="@acct:inv_raw")
    inv, raw = mb.account_number(books, "@acct:inv"), mb.account_number(books, "@acct:inv_raw")
    mb.play(books, WIDGETS)
    assert mb.posted(books, "MV-2026-00001") == [(raw, "debit", D("360.00")), (inv, "credit", D("360.00"))]
    mb.verified(books)


def test_a_move_of_zero_value_moves_stock_and_posts_nothing(engine):
    books = mb.make_books(engine, "move zero", receipts=[("@item:widget", "1", "1.00")])
    before = mb.postings(books)
    card, out = mb.play(books, {**WIDGETS, "lines": [{"item": "Widget", "quantity": "0.0001"}]})
    assert mb.figures(card, "Widget") == ["0.0001", "0.00"]
    assert card.card["books"] == ["The moved stock is worth less than 0.01 USD at book cost; stock moves, but "
                                  "nothing posts to the ledger."]
    assert card.card["needs"]["amount"] == "0.00"
    assert out.text == "Moved stock MV-2026-00001: 0.00 USD at book cost. No ledger posting was needed."
    assert mb.postings(books) == before
    assert mb.held(books, "@item:widget", mb.LEEDS) == ("0.0001", D("0.00"))
    mb.verified(books)


@pytest.mark.parametrize("args, code", [
    ({**WIDGETS, "target": "Main Warehouse"}, "same_warehouse"),
    ({"source": "Main Warehouse", "lines": WIDGETS["lines"]}, "warehouse_missing"),
    ({**WIDGETS, "lines": [{"item": "Widget", "quantity": "101"}]}, "insufficient_stock"),
    ({**WIDGETS, "date": "2026-10-19"}, "backdated"),
    ({**WIDGETS, "request": "REQ-2026-00009"}, "request_unknown"),
])
def test_refusals_write_nothing(engine, args, code):
    books = mb.make_books(engine, f"move refused {code}", receipts=[("@item:widget", "100", "12.00")])
    before = mb.postings(books)
    with pytest.raises(Refusal) as caught:
        mb.propose(books, args)
    assert caught.value.code == code
    assert mb.postings(books) == before
    assert mb.held(books, "@item:widget", mb.LEEDS) == ("0", D("0"))


@pytest.mark.parametrize("currency, rate, value, shown", [("JPY", "120", "3600", "3,600"),
                                                         ("KWD", "12.345", "370.350", "370.350")])
def test_money_at_the_currency_scale(engine, currency, rate, value, shown):
    books = mb.make_books(engine, f"move {currency}", currency, receipts=[("@item:widget", "100", rate)])
    card, out = mb.play(books, WIDGETS)
    assert mb.lines(card)["Widget"] == f"30 unit from Main Warehouse to Leeds at book cost (FIFO): {shown} {currency}"
    assert mb.figures(card, "Widget") == ["30", value]
    assert mb.figures(card, "Total") == [value]
    assert mb.book_figures(card) == [value, value]
    assert card.card["needs"]["amount"] == value
    assert out.text == f"Moved stock MV-2026-00001: {shown} {currency} at book cost."
    assert mb.held(books, "@item:widget", mb.LEEDS) == ("30", D(value))
    inv = mb.account_number(books, "@acct:inv")
    assert mb.posted(books, "MV-2026-00001") == [(inv, "debit", D(value)), (inv, "credit", D(value))]
    mb.verified(books)
