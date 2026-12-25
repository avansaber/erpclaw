"""The rules of the database for money given back on an invoice: the cancel guard, the key of a refund row, and the
word of a written-off invoice.

Made-up books (Acme Services, USD): Hooli's invoice of 100.00 (1 x Support at 100.00), paid by PAY-1 of 100.00.
- PAY-1 gives 100.00 back on the invoice, then the bank takes PAY-1 back: paid is 0.00 and no payment stands, but
  the refund stands. A cancel written straight to the table is refused by the invoice rule (PostgreSQL), because it
  asks for the refunds on the invoice on their own.
- A second row of one refund and one payment with no invoice is refused by the key: an empty invoice counts as one
  value (both editions).
- 60.00 paid, the rest 40.00 written off: the engine refuses 30.00 back with "Undo the write-off first", and the
  invoice rule refuses to change the word "written_off" by a write straight to the table (PostgreSQL).
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from erpclaw_core import door, ledger
from erpclaw_core.common import company_ctx, new_id
from erpclaw_sales import tables as t

from conftest import IS_SQLITE_RUN
from sales_service_books import (_account_id, _collect, _invoice, _invoice_for, _party_id, _play, _refuse,
                                 _repay, books, caller)

_ = (books, caller)
ON_POSTGRES = pytest.mark.skipif(IS_SQLITE_RUN, reason="the rule lives in a PostgreSQL function")


def _paid(eng, owner, monkeypatch, amount="100.00"):
    number = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "1", "rate": "100.00"}])
    _, posted = _collect(eng, owner, monkeypatch, [{
        "customer_id": _party_id(eng, "Hooli"), "amount": amount, "currency": "USD", "date": "2026-11-15",
        "account_id": _account_id(eng, "1195"), "mode": "invoice", "invoice": number}])
    return number, posted["data"]["payments"][0]["number"]


@ON_POSTGRES
def test_a_cancel_with_a_refund_standing_is_refused_by_the_invoice_rule(caller, monkeypatch):
    eng, owner = caller
    number, pay = _paid(eng, owner, monkeypatch)
    _repay(eng, owner, monkeypatch, [{"payment": pay, "amount": "100.00", "currency": "USD", "date": "2026-11-16",
                                      "account_id": _account_id(eng, "1195")}])
    _play(eng, owner, "reverse_payment", {"payment": pay}, monkeypatch, "2026-11-16")
    inv = _invoice(eng, number)
    # 200.00 owed = 100.00 total - (0.00 of payments standing - 100.00 given back): no payment, credit note, discount
    # or write-off stands and the posting is reversed below, so only the refund standing on the invoice refuses it.
    assert (inv["outstanding"], inv["status"]) == (Decimal("200.00"), "submitted")
    with pytest.raises(DBAPIError, match="sales_invoice: a submitted invoice is cancelled only with no payment, "
                                         "credit note, discount or write-off standing and its posting reversed"):
        with eng.begin() as conn:
            ctx = company_ctx(conn)
            ledger.lock_chain(ctx)
            ledger.reverse(ctx, ledger.posting_for_voucher(ctx, "sales_invoice", inv["id"])["id"], ctx.today)
            conn.execute(update(t.invoice).where(t.invoice.c.id == inv["id"]).values(
                status="cancelled", outstanding=Decimal("0.00"), functional_outstanding=Decimal("0.00")))
    assert _invoice(eng, number)["status"] == "submitted"


def test_the_key_of_a_refund_row_counts_an_empty_invoice_as_one_value(caller, monkeypatch):
    eng, owner = caller
    _, posted = _collect(eng, owner, monkeypatch, [{
        "customer_id": _party_id(eng, "Pied Piper"), "amount": "120.00", "currency": "USD", "date": "2026-11-15",
        "account_id": _account_id(eng, "1195"), "mode": "on_account"}])
    pay = posted["data"]["payments"][0]["number"]
    _, made = _repay(eng, owner, monkeypatch, [{"payment": pay, "amount": "40.00", "currency": "USD",
                                                "date": "2026-11-16", "account_id": _account_id(eng, "1195")}])
    with eng.connect() as conn:
        row = dict(conn.execute(select(t.refund_allocation)).mappings().one())
    assert row["invoice_id"] is None
    with pytest.raises(IntegrityError):
        with eng.begin() as conn:
            conn.execute(t.refund_allocation.insert().values({**row, "id": new_id()}))


def test_a_written_off_invoice_keeps_its_word(caller, monkeypatch):
    eng, owner = caller
    number, pay = _paid(eng, owner, monkeypatch, "60.00")
    _play(eng, owner, "write_off_invoice", {"invoice": number}, monkeypatch, "2026-11-16")
    assert (_invoice(eng, number)["outstanding"], _invoice(eng, number)["status"]) == (Decimal("0.00"), "written_off")
    refused = _refuse(eng, owner, "caller_repay", {"items": [{
        "payment": pay, "amount": "30.00", "currency": "USD", "date": "2026-11-16",
        "account_id": _account_id(eng, "1195")}]})
    assert (refused["code"], refused["text"]) == ("is_written_off", f"{number} is written off. Undo the write-off first.")
    refused = door.act(eng, "reverse_payment", {"payment": pay}, owner)
    assert refused["code"] == "is_written_off", refused
    assert _invoice(eng, number)["status"] == "written_off"
    if IS_SQLITE_RUN:
        return
    with pytest.raises(DBAPIError, match="that change is refused"):
        with eng.begin() as conn:
            conn.execute(update(t.invoice).where(t.invoice.c.number == number).values(status="paid"))
