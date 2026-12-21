"""What is owed to suppliers is stated for any number of items: the figure is the full one, to the cent, on books
with more than two hundred paid and open items, for all suppliers and for one.

The books are those of the read-size tests (nineteen opening suppliers, goods, expense and foreign bills, part
payments in both currencies, a payment reversed later and a supplier credit), with and without many small bills of
one supplier before them. The many bills are paid in full, so they add nothing to what is owed: the figures
pinned on the small books hold on the large ones. Each kind of item is counted by its own read, and on file books
the database's work grows in line with the items, not with their square.
"""
from __future__ import annotations

from contextlib import contextmanager

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals, door
from erpclaw_core.common import company_ctx
from erpclaw_core.core_contracts import GetMetric, get_metric
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company
from conftest import IS_SQLITE_RUN
from purchase_report_books import BOARD, CITY, ELM, posted, report
from test_payable_reads_size import ABROAD, _opening, _pay, _story, books  # noqa: F401

pytestmark = pytest.mark.usefixtures("every_feature")

ROUNDS, ROUND = 6, 35
MANY = ROUNDS * ROUND
EACH = "1.07"
ROUND_TOTAL = "37.45"  # ROUND times EACH
POINTER = "For the open bills behind these figures, ask for aged payables as of 15 Nov 2026."
PAST = {"kind": "from_to", "start": "2026-01-01", "end": "2026-09-03"}  # two of the six rounds are paid by then
ROWS = [{"name": CITY, "value": "150.00"}, {"name": ELM, "value": "150.00"}, {"name": ABROAD, "value": "73.34"},
        {"name": "Supplier 01", "value": "10.01"}, {"name": "Supplier 02", "value": "10.01"}]
SMALL_ITEMS = 22  # the items of the small books, paid ones among them


def _bills(eng, owner, count: int) -> None:
    for _ in range(count):
        posted(eng, owner, "record_bill", {"supplier": CITY, "date": "2026-09-01",
                                           "lines": [{"account": "Electricity", "amount": EACH}]})


def _owed(eng, owner, **fields) -> dict:
    out = door.act(eng, "get_metric", {"metric": "payables", **fields}, owner)
    assert out["kind"] == "read", out
    return out


def _each_company_is_answered_from_its_own_items(eng, owner) -> None:
    """A second company in the same books: each figure holds only its company's items."""
    with eng.connect() as conn:
        first = company_ctx(conn).company_id
    other = create_company(eng, "Harbor Co")

    def card(action: str, fields: dict) -> None:
        proposed = approvals.propose(eng, REGISTRY.contracts[action], fields, principal=owner, company_id=other)
        assert proposed.status == "card", (action, proposed.text)
        done = approvals.approve(eng, proposed.approval_id, proposed.digest, principal=owner)
        assert done.status == "committed", (action, done.text)

    card("add_supplier", {"name": CITY})
    card("record_bill", {"supplier": CITY, "date": "2026-11-02",
                         "lines": [{"account": "Electricity", "amount": "12.34"}]})

    def figure(company: str, **fields) -> tuple[str, int]:
        with eng.connect() as conn:
            data = get_metric(company_ctx(conn, company_id=company), GetMetric(metric="payables", **fields)).data
        return data["value"], data["row_count"]

    assert (figure(first)[0], figure(first, supplier=CITY)[0]) == ("553.52", "150.00")
    assert figure(first)[1] == SMALL_ITEMS + MANY
    assert figure(other) == figure(other, supplier=CITY) == ("12.34", 1)


def _a_past_date_is_answered_from_all_its_items(eng, owner) -> None:
    for fields in ({}, {"supplier": CITY}):
        past = _owed(eng, owner, period=PAST, **fields)["data"]
        assert (past["value"], past["row_count"], past["to"]) == ("149.80", MANY, "2026-09-03")
        assert past["rows"] == [{"name": CITY, "value": "149.80"}]
    assert report(eng, owner, "aged_payables", as_of="2026-09-03")["data"]["total"] == "149.80"


def _by_supplier(eng, owner, names, **fields) -> dict:
    return {name: _owed(eng, owner, supplier=name, **fields)["data"]["value"] for name in names}


def test_each_kind_of_item_is_counted_until_it_is_reversed(books):
    """One supplier for each kind of item (an opening balance, a delivery not yet billed, a bill), each paid in
    part, then a delivery and a bill that are cancelled: they count before the date of the reversal only."""
    eng, owner = books
    opened, delivered, billed = "Opening Works", ELM, CITY
    names = (opened, delivered, billed)
    posted(eng, owner, "add_supplier", {"name": opened})
    posted(eng, owner, "record_opening_position", {"supplier_lines": [{"supplier": opened, "amount": "80.00"}]})

    def delivery(quantity: str) -> str:
        return posted(eng, owner, "record_goods_received", {
            "supplier": delivered, "date": "2026-11-02", "settlement": "still_owed",
            "lines": [{"item": BOARD, "quantity": quantity, "rate": "30.00"}]})["data"]["number"]

    def bill_of(amount: str) -> str:
        return posted(eng, owner, "record_bill", {"supplier": billed, "date": "2026-11-02", "lines": [
            {"account": "Electricity", "amount": amount}]})["data"]["number"]

    delivery("10")
    bill_of("70.00")
    cancelled_delivery, cancelled_bill = delivery("2"), bill_of("5.55")
    for name, amount in ((opened, "30.00"), (delivered, "100.00"), (billed, "20.00")):
        _pay(eng, owner, name, amount, "2026-11-10")
    posted(eng, owner, "reverse_goods_received", {"delivery": cancelled_delivery})
    posted(eng, owner, "cancel_bill", {"bill": cancelled_bill})

    with eng.connect() as conn:
        kinds = conn.execute(select(supplier_payable.c.source_type, func.count())
                             .group_by(supplier_payable.c.source_type)).all()
    assert dict(map(tuple, kinds)) == {"opening": 1, "stock_goods_received": 2, "supplier_bill": 2}
    every = _owed(eng, owner)["data"]
    assert (every["value"], every["row_count"]) == ("300.00", 3)
    assert every["rows"] == [{"name": delivered, "value": "200.00"}, {"name": billed, "value": "50.00"},
                             {"name": opened, "value": "50.00"}]
    assert _by_supplier(eng, owner, names) == {opened: "50.00", delivered: "200.00", billed: "50.00"}

    def as_of(day: str) -> dict:
        return {"period": {"kind": "from_to", "start": "2025-01-01", "end": day}}

    before = as_of("2026-11-14")  # both reversals are dated a day later
    past = _owed(eng, owner, **before)["data"]
    assert (past["value"], past["row_count"]) == ("365.55", 5)
    assert _by_supplier(eng, owner, names, **before) == {opened: "50.00", delivered: "260.00", billed: "55.55"}
    unpaid = _owed(eng, owner, **as_of("2026-11-09"))["data"]
    assert (unpaid["value"], unpaid["row_count"]) == ("515.55", 5)


@contextmanager
def _database_steps(conn):
    """The number of instructions the file books' database runs on this connection: its work, not its time."""
    steps = [0]

    def count() -> int:
        steps[0] += 1
        return 0

    raw = conn.connection.driver_connection
    raw.set_progress_handler(count, 1)
    try:
        yield steps
    finally:
        raw.set_progress_handler(None, 1)


@pytest.mark.skipif(not IS_SQLITE_RUN, reason="counts the work of the file books' database")
def test_on_file_books_the_work_grows_in_line_with_the_items(books):
    eng, owner = books
    _opening(eng, owner)

    def work() -> list[int]:
        found = []
        for supplier in (None, CITY):
            with eng.connect() as conn:
                ctx = company_ctx(conn)
                with _database_steps(conn) as steps:
                    get_metric(ctx, GetMetric(metric="payables", supplier=supplier))
            found.append(steps[0])
        return found

    def paid_bills(count: int) -> None:  # items, payments and postings that all grow together
        for _ in range(count // 10):
            _bills(eng, owner, 10)
            _pay(eng, owner, CITY, "10.70", "2026-09-02")

    paid_bills(20)
    first = work()
    paid_bills(20)
    second = work()
    paid_bills(40)
    third = work()
    for one, two, four in zip(first, second, third):
        # Twice the added items: about twice the added work when it is in line, four times with the square.
        assert 0 < two - one and four - two < 3 * (two - one), (first, second, third)


def test_the_figures_of_small_books_stay_as_they_were(books):
    eng, owner = books
    _opening(eng, owner)
    _story(eng, owner)
    every = _owed(eng, owner)
    assert (every["data"]["value"], every["data"]["rows"], every["data"]["row_count"]) == ("553.52", ROWS, SMALL_ITEMS)
    assert "21 suppliers in total; 16 omitted." in every["text"]
    city = _owed(eng, owner, supplier=CITY)
    assert (city["data"]["value"], city["data"]["rows"]) == ("150.00", ROWS[:1])
    assert "omitted" not in city["text"] and POINTER not in city["text"]


def test_more_than_two_hundred_items_are_all_counted(books):
    eng, owner = books
    for day in range(1, ROUNDS):  # paid as they come: one payment card holds only so many items
        _bills(eng, owner, ROUND)
        _pay(eng, owner, CITY, ROUND_TOTAL, f"2026-09-{day + 1:02d}")
    _bills(eng, owner, ROUND)
    owed = _owed(eng, owner)  # paid and open items, more than two hundred together
    assert (owed["data"]["value"], owed["data"]["row_count"]) == (ROUND_TOTAL, MANY)
    assert owed["data"]["rows"] == [{"name": CITY, "value": ROUND_TOTAL}]
    _pay(eng, owner, CITY, ROUND_TOTAL, f"2026-09-{ROUNDS + 1:02d}")
    owed = _owed(eng, owner)  # all paid
    assert (owed["data"]["value"], owed["data"]["rows"], owed["data"]["row_count"]) == ("0.00", [], MANY)
    assert "Nothing outstanding." in owed["text"]
    _a_past_date_is_answered_from_all_its_items(eng, owner)

    _opening(eng, owner)
    _story(eng, owner)
    every = _owed(eng, owner)
    assert (every["data"]["value"], every["data"]["rows"]) == ("553.52", ROWS)
    assert every["data"]["row_count"] == SMALL_ITEMS + MANY
    city = _owed(eng, owner, supplier=CITY)
    assert (city["data"]["value"], city["data"]["rows"]) == ("150.00", ROWS[:1])
    assert city["data"]["row_count"] > MANY
    aged = report(eng, owner, "aged_payables")
    assert aged["data"]["total"] == "553.52"
    if not IS_SQLITE_RUN:  # file books hold one company
        _each_company_is_answered_from_its_own_items(eng, owner)


def test_the_left_out_suppliers_are_counted_and_the_next_question_is_named(books):
    eng, owner = books
    _opening(eng, owner)
    _story(eng, owner)
    assert f"21 suppliers in total; 16 omitted.\n{POINTER}" in _owed(eng, owner)["text"]
    past = _owed(eng, owner, period={"kind": "from_to", "start": "2026-01-01", "end": "2026-10-31"})
    assert past["data"]["to"] == "2026-10-31"
    assert POINTER.replace("15 Nov 2026", "31 Oct 2026") in past["text"]
