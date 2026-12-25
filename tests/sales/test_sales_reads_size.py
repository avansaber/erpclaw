"""The sales reads on books with many documents: the same figures, and statements that do not grow.

One set of books holds what the reads must tell apart: a part allocation, a payment reversed later, credit left
over and part refunded, a credit note, a discount, a write-off, a cancelled invoice, an opening item and a
payment in another currency. Every figure is pinned. Then more payments and invoices are added, and each read
sends the same statements with the same number of parameters as before.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date

import pytest
from sqlalchemy import event, select

from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.periods import Period
from erpclaw_core.plugins import call_service
from erpclaw_sales import invoices, reminders
from erpclaw_sales import tables as t
from tests.conftest import IS_SQLITE_RUN, drop_everything, empty_books

TODAY = "2026-11-15"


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


class Shop:
    def __init__(self, engine, owner, monkeypatch):
        self.engine, self.owner, self.monkeypatch = engine, owner, monkeypatch

    def post(self, action: str, fields: dict, day: str | None = None) -> dict:
        self.monkeypatch.setenv("ERPCLAW_TODAY", day or TODAY)
        card = door.act(self.engine, action, dict(fields), self.owner)
        assert card["kind"] == "card", (action, card)
        done = door.approve(self.engine, card["card_id"], card["digest"], self.owner)
        assert done["kind"] == "posted", (action, done)
        self.monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        return done["data"]

    def invoice(self, customer: str, quantity: str, day: str, currency: str | None = None) -> str:
        line, more = {"item": "Checkup", "quantity": quantity}, {}
        if currency is not None:
            line, more = {**line, "rate": "100.00"}, {"currency": currency}
        return self.post("create_invoice", {"customer": customer, "items": [line], **more}, day)["number"]

    def read(self, caller: str, service: str, args: dict) -> dict:
        with self.engine.connect() as conn:
            return call_service(company_ctx(conn), caller, service, args)

    def ids(self) -> dict[str, str]:
        """Every customer, invoice and opening item id, to the word the pinned figures use."""
        with self.engine.connect() as conn:
            found = {r.id: r.name for r in conn.execute(select(m.party.c.id, m.party.c.name))}
            found |= {r.id: r.number for r in conn.execute(select(t.invoice.c.id, t.invoice.c.number))}
            found |= {r.id: f"opening {r.amount}" for r in conn.execute(select(
                m.customer_opening_receivable.c.id, m.customer_opening_receivable.c.amount))}
        return found


@pytest.fixture
def shop(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        shop = Shop(eng, door.person(eng), monkeypatch)
        shop.post("set_up_company", {"name": "Harborlight Trading", "currency": "USD",
                                     "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC",
                                     "books_start": "2026-01-01"})
        for name in ("Acme Corporation", "Berlin Dental"):
            shop.post("add_customer", {"name": name})
        shop.post("add_item", {"name": "Checkup", "price": "100.00"})
        shop.post("set_exchange_rate", {"currency": "EUR", "rate": "1.10", "date": "2026-10-01"})
        yield shop
    finally:
        drop_everything(eng)
        eng.dispose()


def _story(shop: Shop) -> dict[str, str]:
    """The books of the pinned figures; returns the document numbers."""
    n = {}
    shop.post("record_opening_position", {"customer_lines": [
        {"customer": "Acme Corporation", "amount": "1000.00", "due_date": "2026-02-01"}]})
    n["i1"] = shop.invoice("Acme Corporation", "5", "2026-10-01")
    n["i2"] = shop.invoice("Acme Corporation", "2", "2026-10-01")
    n["i3"] = shop.invoice("Acme Corporation", "3", "2026-10-01")
    n["i4"] = shop.invoice("Berlin Dental", "8", "2026-10-01", currency="EUR")
    n["p1"] = shop.post("record_payment", {"invoice": n["i1"], "amount": "120.00"}, "2026-10-02")["number"]
    n["p2"] = shop.post("record_payment", {"invoice": n["i1"], "amount": "50.00"}, "2026-10-03")["number"]
    n["p3"] = shop.post("record_payment", {"invoice": n["i2"], "amount": "260.00"}, "2026-10-04")["number"]
    shop.post("refund_customer", {"customer": "Acme Corporation", "amount": "25.00"}, "2026-10-05")
    n["p4"] = shop.post("record_payment", {"invoice": n["i4"], "amount": "300.00"}, "2026-10-06")["number"]
    shop.post("create_credit_note", {"invoice": n["i1"], "items": [{"item": "Checkup", "quantity": "1"}]},
              "2026-10-07")
    shop.post("apply_invoice_discount", {"invoice": n["i1"], "amount": "30.00"}, "2026-10-08")
    shop.post("write_off_invoice", {"invoice": n["i1"], "amount": "40.00"}, "2026-10-09")
    shop.post("reverse_payment", {"payment": n["p2"]}, "2026-10-10")
    shop.post("cancel_invoice", {"invoice": n["i3"]}, "2026-10-11")
    n["p5"] = shop.post("record_payment", {"customer": "Acme Corporation", "amount": "400.00",
                                           "oldest_first": True}, "2026-10-12")["number"]
    return n


def _named(value, names: dict[str, str]):
    """The output with every known id as its word, so a figure can be pinned."""
    if isinstance(value, dict):
        return {k: _named(v, names) for k, v in value.items() if k != "account_id"}
    if isinstance(value, list):
        return [_named(v, names) for v in value]
    return names.get(value, value) if isinstance(value, str) else value


def _figures(shop: Shop, n: dict[str, str]) -> dict:
    names = shop.ids()
    out = {}
    with shop.engine.connect() as conn:
        berlin = conn.execute(select(m.party.c.id).where(m.party.c.name == "Berlin Dental")).scalar_one()
    for key, args in (("now", {"as_of": TODAY}), ("before_the_reversal", {"as_of": "2026-10-05"}),
                      ("one_customer", {"as_of": TODAY, "customer_id": berlin})):
        got = shop.read("reports", "sales.open_invoices", args)
        out[key] = {
            "invoices": [(r["invoice"], r["customer"], r["currency"], r["outstanding"],
                          r["functional_outstanding"]) for r in got["invoices"]],
            "credits": [(r["payment"], r["customer"], r["currency"], r["outstanding"],
                         r["functional_outstanding"]) for r in got["credits"]],
            "opening_settled": [(names[r["receivable_id"]], r["settled"]) for r in got["opening_settled"]]}
    for key in ("i1", "i2", "i4"):
        got = shop.read("payments", "sales.invoice_state", {"number": n[key]})
        out[key] = {
            "figures": (got["status"], got["total"], got["outstanding"], got["paid"], got["credited"],
                        got["discounted"], got["written_off"]),
            "payments": [(r["number"], r["date"], r["amount"], r["currency"], r["rate"], r["account_number"])
                         for r in got["payments"]],
            "documents": [[(r["date"], r["amount"]) for r in got[kind]]
                          for kind in ("credit_notes", "discounts", "write_offs")]}
    for key, start, end in (("paid_october", "2026-10-01", "2026-10-31"),
                            ("paid_around_reversal", "2026-10-04", "2026-10-11")):
        got = shop.read("reports", "sales.paid_on_invoices", {"start": start, "end": end})
        out[key] = [(r["invoice"], r["functional_total"], r["paid_before"], r["paid_by_end"])
                    for r in got["rows"]]
    with shop.engine.connect() as conn:
        out["reminders"] = [(inv["number"], cust["name"]) for inv, cust in
                            reminders._open_invoices(company_ctx(conn))]
    return _named(out, names)


def test_the_sales_reads_answer_the_same_figures(shop):
    """Reversed payments, part allocations, a refund, a credit note, an opening item and another currency."""
    n = _story(shop)
    assert _figures(shop, n) == EXPECTED


def test_income_by_customer_after_a_cancel_a_credit_note_and_a_reversal(shop):
    """The same books as the reads above; the report reads the ledger, so a cancelled invoice nets to nothing."""
    _story(shop)
    got = door.act(shop.engine, "get_report", {"report": "income_by_customer", "period": {
        "kind": "from_to", "start": "2026-01-01", "end": "2026-12-31"}}, shop.owner)
    assert got["kind"] == "read", got
    assert [(r["customer"], r["invoiced"], r["credit_notes"], r["net"]) for r in got["data"]["rows"]] == [
        ("Berlin Dental", "880.00", "0", "880.00"),
        ("Acme Corporation", "700.00", "130.00", "570.00")]
    assert "no_customer" not in got["data"] and got["data"]["total"] == "1450.00"


def test_paid_on_invoices_with_the_start_after_the_end_names_the_same_invoices(shop):
    """The two days the other way round: the same invoices, their two paid figures swapped."""
    _story(shop)

    def rows(start: str, end: str) -> list[tuple]:
        got = shop.read("reports", "sales.paid_on_invoices", {"start": start, "end": end})
        return [(r["invoice"], r["paid_before"], r["paid_by_end"]) for r in got["rows"]]

    forward = rows("2026-10-05", "2026-10-31")
    assert forward
    assert rows("2026-11-01", "2026-10-04") == [(number, after, before) for number, before, after in forward]


def _more(shop: Shop, n: dict[str, str]) -> None:
    """More payments on other invoices, and more open invoices of new customers."""
    for k in range(4):
        name = f"Customer {k}"
        shop.post("add_customer", {"name": name})
        paid = shop.invoice(name, "1", "2026-10-13")
        shop.post("record_payment", {"invoice": paid, "amount": "100.00"}, "2026-10-13")
        part = shop.invoice(name, "2", "2026-10-13")
        shop.post("record_payment", {"invoice": part, "amount": "10.00"}, "2026-10-14")


# Reads of documents the caller names by id: PostgreSQL carries the ids in an array, file books in parts, one
# parameter each, so there only the number of statements stays.
NAMED_BY_THE_CALLER = ("voucher_numbers", "sales_figures")


def _comparable(sent: dict) -> dict:
    return {name: got[0] if IS_SQLITE_RUN and name in NAMED_BY_THE_CALLER else got for name, got in sent.items()}


def _sent(shop: Shop, read) -> tuple[int, int]:
    """How many statements a read sends, and with how many parameters in all."""
    with statements(shop.engine) as seen:
        read()
    return len(seen), sum(count for _, count in seen)


READS = {
    "open_invoices": lambda shop, n: shop.read("reports", "sales.open_invoices", {"as_of": TODAY}),
    "invoice_state": lambda shop, n: shop.read("payments", "sales.invoice_state", {"number": n["i1"]}),
    "paid_on_invoices": lambda shop, n: shop.read("reports", "sales.paid_on_invoices",
                                                  {"start": "2026-10-01", "end": "2026-10-31"}),
}


def _open_for_reminders(shop: Shop, n: dict) -> None:
    with shop.engine.connect() as conn:
        reminders._open_invoices(company_ctx(conn))


READS["reminders"] = _open_for_reminders


def _sales_figures(shop: Shop, n: dict) -> list:
    """The sales behind the sales figures of the year."""
    with shop.engine.connect() as conn:
        return invoices._submitted_in(company_ctx(conn), Period(date(2026, 1, 1), date(2026, 12, 31), "in 2026"), None, None)


def _numbers(shop: Shop, n: dict) -> None:
    """The number lookup for every invoice's and payment's posting, as the general ledger asks it."""
    with shop.engine.connect() as conn:
        pairs = [{"voucher_type": kind, "voucher_id": vid} for kind, table in
                 (("sales_invoice", t.invoice), ("sales_payment", t.payment))
                 for vid in conn.execute(select(table.c.id)).scalars()]
    got = shop.read("reports", "sales.voucher_numbers", {"pairs": pairs, "number": None})
    assert len(got["numbers"]) == len(pairs)


READS["sales_figures"] = _sales_figures
READS["voucher_numbers"] = _numbers


def test_the_sales_reads_do_not_grow_with_the_books(shop):
    n = _story(shop)
    few = {name: _sent(shop, lambda: read(shop, n)) for name, read in READS.items()}
    _more(shop, n)
    many = {name: _sent(shop, lambda: read(shop, n)) for name, read in READS.items()}
    assert _comparable(many) == _comparable(few)


CREDIT = ("PAY-2026-00003", "Acme Corporation", "USD", "-35.00", "-35.00")
EXPECTED = {
    "now": {"invoices": [("INV-2026-00001", "Acme Corporation", "USD", "210.00", "210.00"),
                         ("INV-2026-00004", "Berlin Dental", "EUR", "500.00", "550.00")],
            "credits": [CREDIT], "opening_settled": [("opening 1000.00", "400.00")]},
    "before_the_reversal": {"invoices": [("INV-2026-00001", "Acme Corporation", "USD", "330.00", "330.00"),
                                         ("INV-2026-00003", "Acme Corporation", "USD", "300.00", "300.00"),
                                         ("INV-2026-00004", "Berlin Dental", "EUR", "800.00", "880.00")],
                            "credits": [CREDIT], "opening_settled": []},
    "one_customer": {"invoices": [("INV-2026-00004", "Berlin Dental", "EUR", "500.00", "550.00")],
                     "credits": [], "opening_settled": []},
    "i1": {"figures": ("partly_paid", "500.00", "210.00", "120.00", "100.00", "30.00", "40.00"),
           "payments": [("PAY-2026-00001", "2026-10-02", "120.00", "USD", None, "1100")],
           "documents": [[("2026-10-07", "100.00")], [("2026-10-08", "30.00")], [("2026-10-09", "40.00")]]},
    "i2": {"figures": ("paid", "200.00", "0.00", "200.00", "0.00", "0.00", "0.00"),
           "payments": [("PAY-2026-00003", "2026-10-04", "200.00", "USD", None, "1100")],
           "documents": [[], [], []]},
    "i4": {"figures": ("partly_paid", "800.00", "500.00", "300.00", "0.00", "0.00", "0.00"),
           "payments": [("PAY-2026-00004", "2026-10-06", "300.00", "EUR", "1.1", "1100")],
           "documents": [[], [], []]},
    # INV-2026-00003 was cancelled on 11 Oct, in both periods: a cancel in the period is a change, with nothing paid.
    "paid_october": [("INV-2026-00001", "500.00", "0.00", "120.00"), ("INV-2026-00002", "200.00", "0.00", "200.00"),
                     ("INV-2026-00003", "300.00", "0.00", "0.00"), ("INV-2026-00004", "880.00", "0.00", "330.00")],
    "paid_around_reversal": [("INV-2026-00001", "500.00", "170.00", "120.00"),
                             ("INV-2026-00002", "200.00", "0.00", "200.00"),
                             ("INV-2026-00003", "300.00", "0.00", "0.00"),
                             ("INV-2026-00004", "880.00", "0.00", "330.00")],
    "reminders": [("INV-2026-00001", "Acme Corporation"), ("INV-2026-00004", "Berlin Dental")],
}
