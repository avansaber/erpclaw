"""The purchase reads on books with many documents: the same figures, and statements that do not grow.

The books hold a part payment, a payment reversed later, a supplier credit, a bill in another currency, an
opening item and a return. Every figure is pinned. Then more orders, receipts, bills, payments and credits are
added, and each read sends the same statements with the same number of parameters as before.
"""
from __future__ import annotations

from contextlib import contextmanager

import pytest
from sqlalchemy import event, select

from conftest import IS_SQLITE_RUN
from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import call_service
from erpclaw_purchases import credits
from erpclaw_purchases import tables as t
from purchase_report_books import (BOARD, CITY, ELM, WIRE, bill, order, pay, posted, receive, report,
                                   send_back, setup_books)

pytestmark = pytest.mark.usefixtures("every_feature")


@pytest.fixture
def books(monkeypatch, tmp_path):
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    yield from setup_books(monkeypatch)


@contextmanager
def statements(engine):
    """Every statement the engine sends, with the number of parameters it carries."""
    seen: list[tuple[str, int]] = []

    def note(conn, cursor, statement, parameters, context, executemany):
        seen.append((statement, len(parameters or ())))

    event.listen(engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", note)


def _read(eng, caller: str, service: str, args: dict) -> dict:
    with eng.connect() as conn:
        return call_service(company_ctx(conn), caller, service, args)


def _story(eng, owner) -> str:
    """The books of the pinned figures; returns the first order's number."""
    posted(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.10", "date": "2026-11-01"})
    first = order(eng, owner, ELM, [(BOARD, "10", "30.00")])
    receipt = receive(eng, owner, first, [(BOARD, "10")])
    bill(eng, owner, ELM, [(BOARD, "10", "30.00", first, receipt)])
    pay(eng, owner, ELM, "120.00")
    reversed_payment = pay(eng, owner, ELM, "50.00")
    posted(eng, owner, "reverse_supplier_payment", {"payment": reversed_payment})
    second = order(eng, owner, CITY, [(WIRE, "4", "18.00")])
    receipt = receive(eng, owner, second, [(WIRE, "4")])
    credited = bill(eng, owner, CITY, [(WIRE, "4", "18.00", second, receipt)])
    posted(eng, owner, "record_supplier_credit", {"bill": credited, "lines": [{"item": WIRE, "quantity": "1"}]})
    posted(eng, owner, "record_bill", {"supplier": CITY, "currency": "EUR",
                                       "lines": [{"account": "Electricity", "amount": "100.00"}]})
    third = order(eng, owner, ELM, [(WIRE, "5", "20.00")])
    receipt = receive(eng, owner, third, [(WIRE, "5")])
    send_back(eng, owner, receipt, WIRE, "2")
    posted(eng, owner, "record_opening_position", {"supplier_lines": [{"supplier": CITY, "amount": "200.00"}]})
    return first


def _figures(eng, owner, first: str) -> dict:
    out = {}
    listed = door.act(eng, "list_bills", {"status": "all"}, owner)
    out["bills"] = [" ".join(line.split()) for line in listed["text"].splitlines()]
    out["history"] = [(r["supplier"], r["ordered"], r["billed"], r["paid"])
                      for r in report(eng, owner, "supplier_purchase_history")["data"]["rows"]]
    out["order"] = [(r["item"], r["billed_value"], r["paid_value"])
                    for r in report(eng, owner, "purchase_order_status", order=first)["data"]["rows"]]
    out["credits"] = [(r["number"], r["supplier"], r["total"], [a["amount"] for a in r["taken"]])
                      for r in _read(eng, "reports", "purchases.supplier_credits", {"as_of": "2026-12-31"})["credits"]]
    receipts = door.act(eng, "list_goods_receipts", {}, owner)
    out["receipts"] = sorted((r["number"], r["supplier"], r["order"], r["total"]) for r in receipts["data"]["rows"])
    return out


def test_the_purchase_reads_answer_the_same_figures(books):
    """A part payment, a reversed one, a supplier credit, another currency, an opening item and a return."""
    eng, owner = books
    first = _story(eng, owner)
    assert _figures(eng, owner, first) == EXPECTED


def _more(eng, owner) -> None:
    """More orders, receipts, bills, payments and credits."""
    for k in range(3):
        number = order(eng, owner, ELM, [(BOARD, "2", "30.00")])
        receipt = receive(eng, owner, number, [(BOARD, "2")])
        new = bill(eng, owner, ELM, [(BOARD, "2", "30.00", number, receipt)])
        pay(eng, owner, ELM, "10.00")
        posted(eng, owner, "record_supplier_credit", {"bill": new, "lines": [{"item": BOARD, "quantity": "1"}]})


def _sent(eng, read) -> tuple[int, int]:
    with statements(eng) as seen:
        read()
    return len(seen), sum(count for _, count in seen)


def _numbers(eng, owner) -> None:
    """The number lookup for every bill's posting, as the general ledger asks it."""
    with eng.connect() as conn:
        ids = conn.execute(select(t.purchase_bill.c.id)).scalars().all()
    pairs = [{"voucher_type": "supplier_bill", "voucher_id": i} for i in ids]
    got = _read(eng, "reports", "purchases.voucher_numbers", {"pairs": pairs, "number": None})
    assert len(got["numbers"]) == len(ids)


def _open_credits(eng) -> None:
    """The open credits of the supplier most credits come from, as a new bill's plan reads them."""
    with eng.connect() as conn:
        supplier = conn.execute(select(m.party.c.id).where(m.party.c.name == ELM)).scalar_one()
        credits.open_credits(company_ctx(conn), supplier)


READS = {
    "list_bills": lambda eng, owner: door.act(eng, "list_bills", {"status": "all"}, owner),
    "supplier_history": lambda eng, owner: report(eng, owner, "supplier_purchase_history"),
    "supplier_credits": lambda eng, owner: _read(eng, "reports", "purchases.supplier_credits",
                                                 {"as_of": "2026-12-31"}),
    "goods_receipts": lambda eng, owner: door.act(eng, "list_goods_receipts", {}, owner),
    "voucher_numbers": _numbers,
    "open_credits": lambda eng, owner: _open_credits(eng),
}


def _comparable(sent: dict) -> dict:
    """The number lookup names its documents by id: PostgreSQL carries the ids in an array, file books in parts,
    one parameter each, so there only the number of statements stays."""
    return {name: got[0] if IS_SQLITE_RUN and name == "voucher_numbers" else got for name, got in sent.items()}


def test_the_purchase_reads_do_not_grow_with_the_books(books):
    eng, owner = books
    _story(eng, owner)
    _more(eng, owner)  # the named supplier has credits before the first count too
    few = {name: _sent(eng, lambda: read(eng, owner)) for name, read in READS.items()}
    _more(eng, owner)
    many = {name: _sent(eng, lambda: read(eng, owner)) for name, read in READS.items()}
    assert _comparable(many) == _comparable(few)


EXPECTED = {
    "bills": ["All bills: 3. Submitted bills total 100.00 EUR, still owed 100.00 EUR.",
              "Submitted bills total 372.00 USD, still owed 234.00 USD.",
              "BILL-2026-00001 15 Nov 2026 Elm Bearing Foundry 300.00 outstanding 180.00 partly paid",
              "BILL-2026-00002 15 Nov 2026 City Power 72.00 outstanding 54.00 partly paid",
              "BILL-2026-00003 15 Nov 2026 City Power 100.00 outstanding 100.00 unpaid"],
    "history": [("City Power", "72.00", "164.00", "0.00"), ("Elm Bearing Foundry", "400.00", "300.00", "120.00")],
    "order": [("Circuit Board", "300.00", "120.00")],
    "credits": [("PCN-2026-00001", "City Power", "18.00", ["18.00"])],
    "receipts": [("PRN-2026-00001", "Elm Bearing Foundry", "PO-2026-00001", "300.00"),
                 ("PRN-2026-00002", "City Power", "PO-2026-00002", "72.00"),
                 ("PRN-2026-00003", "Elm Bearing Foundry", "PO-2026-00003", "100.00")],
}
