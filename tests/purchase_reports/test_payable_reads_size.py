"""What is owed to suppliers, aged payables, the cash basis and the core's number lookup on books with many
documents: the same figures to the cent, and statements that do not grow.

The books hold opening items of nineteen suppliers, goods, expense and foreign bills, part payments in both
currencies, a payment reversed later and a supplier credit.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import IS_SQLITE_RUN
from erpclaw_core import dialect, door, voucher_numbers
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.payable_tables import supplier_payment
from purchase_report_books import (BOARD, CITY, ELM, bill, order, posted, receive, report, setup_books)
from test_purchase_reads_size import statements

pytestmark = pytest.mark.usefixtures("every_feature")

OTHERS = [f"Supplier {k:02d}" for k in range(1, 20)]
ABROAD = OTHERS[-1]  # billed in euros, with no opening item


@pytest.fixture
def books(monkeypatch, tmp_path):
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    yield from setup_books(monkeypatch)


def _opening(eng, owner) -> None:
    """One opening item for each of nineteen suppliers."""
    for name in OTHERS:
        posted(eng, owner, "add_supplier", {"name": name})
    posted(eng, owner, "record_opening_position", {"supplier_lines": [
        {"supplier": CITY, "amount": "200.00"}, *({"supplier": name, "amount": "10.01"} for name in OTHERS[:-1])]})


def _pay(eng, owner, supplier: str, amount: str, day: str, **fields) -> str:
    return posted(eng, owner, "pay_supplier", {"supplier": supplier, "amount": amount, "pay_from": "Bank",
                                               "date": day, **fields})["data"]["number"]


def _story(eng, owner) -> None:
    for day, rate in (("2026-10-01", "1.10"), ("2026-11-01", "1.20")):
        posted(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": rate, "date": day})
    number = order(eng, owner, ELM, [(BOARD, "10", "30.00")])
    receipt = receive(eng, owner, number, [(BOARD, "10")])
    goods = bill(eng, owner, ELM, [(BOARD, "10", "30.00", number, receipt)])
    posted(eng, owner, "record_bill", {"supplier": CITY, "date": "2026-10-05",
                                       "lines": [{"account": "Electricity", "amount": "300.00"}]})
    posted(eng, owner, "record_bill", {"supplier": ABROAD, "date": "2026-10-05", "currency": "EUR",
                                       "lines": [{"account": "Electricity", "amount": "100.00"}]})
    _pay(eng, owner, CITY, "250.00", "2026-10-20")
    _pay(eng, owner, CITY, "100.00", "2026-11-05")
    _pay(eng, owner, ABROAD, "33.33", "2026-11-06", currency="EUR")
    _pay(eng, owner, ELM, "120.00", "2026-11-15")
    undone = _pay(eng, owner, CITY, "30.00", "2026-11-10")
    posted(eng, owner, "reverse_supplier_payment", {"payment": undone})
    posted(eng, owner, "record_supplier_credit", {"bill": goods, "lines": [{"item": BOARD, "quantity": "1"}]})


def _pairs(eng) -> set[tuple[str, str]]:
    with eng.connect() as conn:
        paid = {("supplier_payment", key) for key in conn.execute(select(supplier_payment.c.id)).scalars()}
        opened = {("opening", key) for key in conn.execute(select(m.posting.c.voucher_id).where(
            m.posting.c.voucher_type == "opening")).scalars()}
    return paid | opened


def _numbers(eng, pairs) -> dict:
    with eng.connect() as conn:
        return voucher_numbers.numbers_for_pairs(company_ctx(conn), pairs)


def _aged(eng, owner, **fields) -> dict:
    return report(eng, owner, "aged_payables", **fields)["data"]


def _owed(eng, owner, **fields) -> dict:
    out = door.act(eng, "get_metric", {"metric": "payables", **fields}, owner)
    assert out["kind"] == "read", out
    return out


def _cash(eng, owner, month: str, last: str) -> dict:
    return report(eng, owner, "profit_and_loss", basis="cash",
                  period={"kind": "from_to", "start": f"2026-{month}-01", "end": f"2026-{month}-{last}"})


def _figures(eng, owner) -> dict:
    aged = _aged(eng, owner)
    owed = _owed(eng, owner)["data"]
    cash = {month: _cash(eng, owner, month, last)["data"] for month, last in (("10", "31"), ("11", "15"))}
    pairs = _pairs(eng)
    numbers = _numbers(eng, pairs)
    return {
        "aged_total": aged["total"],
        "aged": sorted((r["supplier"], r["source_type"], r["outstanding"], r.get("transaction_outstanding"))
                       for r in aged["rows"] if r["supplier"] in (CITY, ELM, OTHERS[0], ABROAD)),
        "aged_city": _aged(eng, owner, supplier=CITY)["total"],
        "owed": owed["value"],
        "owed_city": _owed(eng, owner, supplier=CITY)["data"]["value"],
        "cash": {month: (data["expense_total"], [(r["number"], r["amount"]) for r in data["rows"]])
                 for month, data in cash.items()},
        "numbers": (len(pairs), len(numbers), sorted({number.split("-")[0] for number in numbers.values()})),
    }


def test_the_payable_reads_answer_the_same_figures(books):
    eng, owner = books
    _opening(eng, owner)
    _story(eng, owner)
    assert _figures(eng, owner) == EXPECTED


def _sent(eng, read, mark: str) -> tuple[int, int]:
    """How many statements of the read hold `mark`, and the parameters they carry together."""
    with statements(eng) as seen:
        read()
    held = [count for statement, count in seen if mark in statement]
    assert held, mark
    return len(held), sum(held)


PAID_READS = {
    "aged_payables": lambda eng, owner: _aged(eng, owner),
    "owed": lambda eng, owner: _owed(eng, owner),
    "cash_basis": lambda eng, owner: _cash(eng, owner, "11", "15"),
}


def test_the_payable_reads_do_not_grow_with_the_payments(books):
    eng, owner = books
    _opening(eng, owner)
    _story(eng, owner)

    def measure() -> dict:
        return {name: _sent(eng, lambda: read(eng, owner), "supplier_payment_allocation")
                for name, read in PAID_READS.items()}

    few = measure()
    for k in range(3):
        posted(eng, owner, "record_bill", {"supplier": CITY, "date": "2026-11-02",
                                           "lines": [{"account": "Electricity", "amount": "40.00"}]})
        _pay(eng, owner, CITY, "15.00", "2026-11-12")
    assert measure() == few


def test_aged_payables_does_not_grow_with_the_opening_items(books):
    eng, owner = books
    _opening(eng, owner)

    def sent(**fields) -> tuple[int, int]:
        return _sent(eng, lambda: _aged(eng, owner, **fields), "reverses_posting_id")

    one, every = sent(supplier=CITY), sent()  # one opening item, and all of them
    assert every[0] == one[0] and every[1] <= one[1]


def test_the_core_number_lookup_does_not_grow_with_the_pairs(books, monkeypatch):
    """PostgreSQL carries the asked ids in one array; file books in slices, made small here."""
    eng, owner = books
    _opening(eng, owner)
    _story(eng, owner)
    pairs = sorted(_pairs(eng))
    paid = [pair for pair in pairs if pair[0] == "supplier_payment"]
    opened = [pair for pair in pairs if pair[0] == "opening"]
    monkeypatch.setattr(dialect, "_IN_SIZE", 2)

    def largest(asked) -> int:
        with statements(eng) as seen:
            found = _numbers(eng, set(asked))
        assert set(found) == set(asked)
        return max(count for _, count in seen)

    assert len(paid) == 5 and len(opened) == 1  # an opening position posts once, whatever its lines
    assert largest(paid + opened) == largest(paid[:2] + opened)


EXPECTED = {
    "aged_total": "553.52",
    "aged": [(CITY, "supplier_bill", "150.00", None),
             (ELM, "supplier_bill", "150.00", None),
             ("Supplier 01", "opening", "10.01", None),
             (ABROAD, "supplier_bill", "73.34", "66.67")],
    "aged_city": "150.00",
    "owed": "553.52",
    "owed_city": "150.00",
    "cash": {"10": ("50.00", [("6000", "50.00"), ("6200", "50.00")]),
             "11": ("140.00", [("6000", "140.00"), ("6200", "136.66"), ("6810", "3.34")])},
    "numbers": (6, 6, ["OP", "SPAY"]),
}
