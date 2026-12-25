"""The places that show what is paid on an invoice, after money was given back on it.

Made-up books (Acme Services, USD): Hooli's invoice of 100.00 (1 x Support at 100.00, 10 Nov), due 10 Dec.
- 15 Nov: card payment PAY-1 of 100.00. Owes 0.00, paid.
- 16 Nov: the provider gives 50.00 back. Owes 50.00, partly paid.
- 17 Nov: the bank takes PAY-1 back. Owes 150.00, submitted: paid is -50.00.
- 18 Nov: Hooli pays 20.00 (PAY-2). Owes 130.00.
- 19 Nov: the refund is undone. Owes 80.00, partly paid.
- 20 Nov: Hooli pays the rest, 80.00 (PAY-3). Owes 0.00, paid.
After each step each reader says what the books say: the invoice state, the invoice page and its text, the status
and the owed amount in the export on that day, the file of allocations, the open invoices on that day, what was
paid by that day (the cash basis), and the due reminders. After the last step the readers that take a day say the
same on each past day.
The second history: a payment of 110.00 on an invoice of 90.00 leaves 20.00 ahead; 30.00 back takes the 20.00
ahead first and 10.00 off the invoice. The open invoices show the money ahead only for rows without an invoice,
and a payment that went back as a whole is not offered for a refund again.
"""
from __future__ import annotations

import os
import re
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import update

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.documents import pdf as core_pdf
from erpclaw_sales import reminders, document_reads, export_files as ef, make_invoice, paid_reads, report_reads
from erpclaw_sales_documents.documents import get_invoice_model
from erpclaw_sales_documents.documents import to_document_model
from erpclaw_payments import hand_refunds

from sales_service_books import (_account_id, _collect, _invoice, _invoice_for, _party_id, _play, _repay, books,
                                 caller)

_ = (books, caller)
D = Decimal
START = date(2026, 11, 1)


def _read(eng, owner, action, fields, day):
    os.environ["ERPCLAW_TODAY"] = day
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "read", out
    return out


def _ctx_read(eng, day, work):
    """`work(ctx)` on a read connection with today set to `day`."""
    os.environ["ERPCLAW_TODAY"] = day
    with eng.connect() as conn:
        return work(company_ctx(conn))


def _readers(eng, owner, number, day):
    """What every reader of the invoice says on `day`, as it is today in the books."""
    state = _ctx_read(eng, day, lambda ctx: make_invoice.invoice_state(ctx, make_invoice.InvoiceStateIn(number=number)))
    page = _ctx_read(eng, day, lambda ctx: document_reads.invoice_document_fn(
        ctx, document_reads.InvoiceDocumentIn(number=number)))
    text = _read(eng, owner, "get_invoice_document", {"invoice": number}, day)["text"]
    shown = date.fromisoformat(day)
    exported = _ctx_read(eng, day, lambda ctx: ef._invoices(ctx, START, shown)[1])
    files = _ctx_read(eng, day, lambda ctx: ef._allocations(ctx, START, shown)[1])
    listed = _ctx_read(eng, day, lambda ctx: report_reads.open_invoices_fn(
        ctx, report_reads.OpenInvoicesIn(as_of=shown)))
    by_day = _ctx_read(eng, day, lambda ctx: paid_reads.paid_on_invoices_fn(
        ctx, paid_reads.PaidOnInvoicesIn(start=START, end=shown)))
    due = _read(eng, owner, "list_due_reminders", {"date": "2026-12-13"}, day)["data"]["rows"]
    return {
        "state": (state["status"], state["outstanding"], state["paid"], state["given_back"],
                  [(p["number"], p["left"]) for p in state["payments"]],
                  [(r["number"], r["amount"]) for r in state["refunds"]]),
        "page": (page["paid"], page["given_back"]),
        "text": (re.search(r"Paid (-?\d+\.\d\d)\.", text).group(1),
                 (re.search(r"Given back (\d+\.\d\d)\.", text) or [None, None])[1]),
        "export": [(r["status"], r["outstanding"]) for r in exported if r["number"] == number],
        "allocations": [(r["payment"], r["amount"]) for r in files if r["invoice"] == number],
        "open": [r["outstanding"] for r in listed["invoices"] if r["invoice"] == number],
        "credits": [(r["payment"], r["outstanding"]) for r in listed["credits"]],
        "cash": [(r["paid_before"], r["paid_by_end"]) for r in by_day["rows"] if r["invoice"] == number],
        "reminder": [(r["paid"], r["outstanding"]) for r in due if r["invoice"] == number],
    }


def _step(owes, status, paid, gross, back, payments, refunds, allocations, cash):
    return {
        "state": (status, owes, paid, back, payments, refunds),
        "page": (gross, back),
        "text": (gross, back if back != "0.00" else None),
        "export": [(status, owes)],
        "allocations": allocations,
        "open": [] if owes == "0.00" else [owes],
        "credits": [],
        "cash": cash,
        "reminder": [] if status not in ("submitted", "partly_paid") else [(paid, owes)],
    }


def test_every_reader_after_each_step_and_on_each_past_day(caller, monkeypatch):
    eng, owner = caller
    with eng.begin() as conn:
        conn.execute(update(m.party).where(m.party.c.name == "Hooli").values(email="ap@hooli.example"))
    _play(eng, owner, "set_reminder_plan", {"steps": [3, 7, 14]}, monkeypatch, "2026-11-01")
    number = _invoice_for(eng, owner, monkeypatch, "Hooli",
                          [{"item": "Support", "quantity": "1", "rate": "100.00"}])
    hooli, clearing = _party_id(eng, "Hooli"), _account_id(eng, "1195")
    _, posted = _collect(eng, owner, monkeypatch, [{
        "customer_id": hooli, "amount": "100.00", "currency": "USD", "date": "2026-11-15",
        "account_id": clearing, "mode": "invoice", "invoice": number}])
    pay = posted["data"]["payments"][0]["number"]
    first = _readers(eng, owner, number, "2026-11-15")
    assert first == _step("0.00", "paid", "100.00", "100.00", "0.00", [(pay, "100.00")], [],
                          [(pay, "100.00")], [("0.00", "100.00")])

    _, posted = _repay(eng, owner, monkeypatch, [{"payment": pay, "amount": "50.00", "currency": "USD",
                                                  "date": "2026-11-16", "account_id": clearing}])
    refund = posted["data"]["refunds"][0]["refund_number"]
    assert _readers(eng, owner, number, "2026-11-16") == _step(
        "50.00", "partly_paid", "50.00", "100.00", "50.00", [(pay, "50.00")], [(refund, "50.00")],
        [(pay, "100.00"), (pay, "-50.00")], [("0.00", "50.00")])

    _play(eng, owner, "reverse_payment", {"payment": pay}, monkeypatch, "2026-11-17")
    assert _readers(eng, owner, number, "2026-11-17") == _step(
        "150.00", "submitted", "-50.00", "0.00", "50.00", [], [(refund, "50.00")],
        [(pay, "-50.00")], [("0.00", "-50.00")])

    _, paid = _play(eng, owner, "record_payment", {"invoice": number, "amount": "20.00", "account": "1100"},
                    monkeypatch, "2026-11-18")
    second = paid["data"]["number"]
    assert f"Applied to {number} 20.00 USD (now open)." in paid["text"], paid["text"]  # owes 130.00 of 100.00
    assert _readers(eng, owner, number, "2026-11-18") == _step(
        "130.00", "submitted", "-30.00", "20.00", "50.00", [(second, "20.00")], [(refund, "50.00")],
        [(pay, "-50.00"), (second, "20.00")], [("0.00", "-30.00")])

    _play(eng, owner, "reverse_refund", {"refund": refund}, monkeypatch, "2026-11-19")
    assert _readers(eng, owner, number, "2026-11-19") == _step(
        "80.00", "partly_paid", "20.00", "20.00", "0.00", [(second, "20.00")], [],
        [(second, "20.00")], [("0.00", "20.00")])

    _, last = _play(eng, owner, "record_payment", {"invoice": number, "amount": "80.00", "account": "1100"},
                    monkeypatch, "2026-11-20")
    third = last["data"]["number"]
    assert f"Applied to {number} 80.00 USD (now paid)." in last["text"], last["text"]
    assert _readers(eng, owner, number, "2026-11-20") == _step(
        "0.00", "paid", "100.00", "100.00", "0.00", [(second, "20.00"), (third, "80.00")], [],
        [(second, "20.00"), (third, "80.00")], [("0.00", "100.00")])

    # Each past day, read now: what the invoice owed and what was paid by the end of that day.
    owed = {14: "100.00", 15: "0.00", 16: "50.00", 17: "150.00", 18: "130.00", 19: "80.00", 20: "0.00"}
    words = {14: "submitted", 15: "paid", 16: "partly_paid", 17: "submitted", 18: "submitted", 19: "partly_paid",
             20: "paid"}
    nets = {13: "0.00", 14: "0.00", 15: "100.00", 16: "50.00", 17: "-50.00", 18: "-30.00", 19: "20.00",
            20: "100.00"}
    for day, amount in owed.items():
        shown = date(2026, 11, day)
        exported = _ctx_read(eng, "2026-11-20", lambda ctx: ef._invoices(ctx, START, shown)[1])
        assert [(r["status"], r["outstanding"]) for r in exported if r["number"] == number] == [
            (words[day], amount)], day
        listed = _ctx_read(eng, "2026-11-20", lambda ctx: report_reads.open_invoices_fn(
            ctx, report_reads.OpenInvoicesIn(as_of=shown)))
        assert [r["outstanding"] for r in listed["invoices"] if r["invoice"] == number] == (
            [] if amount == "0.00" else [amount]), day
        assert listed["credits"] == [], day
        cash = _ctx_read(eng, "2026-11-20", lambda ctx: paid_reads.paid_on_invoices_fn(
            ctx, paid_reads.PaidOnInvoicesIn(start=shown, end=shown)))
        assert [(r["paid_before"], r["paid_by_end"]) for r in cash["rows"]] == (
            [] if nets[day - 1] == nets[day] else [(nets[day - 1], nets[day])]), day


def test_money_ahead_shows_only_rows_without_an_invoice_and_a_payment_with_nothing_left_is_not_offered(
        caller, monkeypatch):
    eng, owner = caller
    number = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "2"}], "2026-11-01")
    hooli, clearing = _party_id(eng, "Hooli"), _account_id(eng, "1195")
    _, posted = _collect(eng, owner, monkeypatch, [{
        "customer_id": hooli, "amount": "110.00", "currency": "USD", "date": "2026-11-15",
        "account_id": clearing, "mode": "oldest_first"}])
    pay = posted["data"]["payments"][0]["number"]
    # 20.00 is ahead. 30.00 back takes the 20.00 ahead first and 10.00 off the invoice.
    _repay(eng, owner, monkeypatch, [{"payment": pay, "amount": "30.00", "currency": "USD",
                                      "date": "2026-11-17", "account_id": clearing}], "2026-11-17")

    def listed(day):
        shown = date.fromisoformat(day)
        out = _ctx_read(eng, "2026-11-17", lambda ctx: report_reads.open_invoices_fn(
            ctx, report_reads.OpenInvoicesIn(as_of=shown)))
        return ([r["outstanding"] for r in out["invoices"]], [(r["payment"], r["outstanding"]) for r in out["credits"]])

    assert listed("2026-11-16") == ([], [(pay, "-20.00")])
    assert listed("2026-11-17") == (["10.00"], [])

    def state():
        return _ctx_read(eng, "2026-11-17", lambda ctx: make_invoice.invoice_state(
            ctx, make_invoice.InvoiceStateIn(number=number)))

    assert [(p["number"], p["left"]) for p in state()["payments"]] == [(pay, "80.00")]
    _repay(eng, owner, monkeypatch, [{"payment": pay, "amount": "80.00", "currency": "USD",
                                      "date": "2026-11-17", "account_id": clearing, "invoice": number}], "2026-11-17")
    assert _invoice(eng, number)["outstanding"] == D("90.00")
    after = state()
    assert [(p["number"], p["left"]) for p in after["payments"]] == [(pay, "0.00")]
    assert (after["paid"], after["given_back"]) == ("0.00", "90.00")
    with pytest.raises(Refusal) as refused:
        hand_refunds._the_payment(number, after, None)
    assert refused.value.code == "refund_exceeds_payment"


def test_the_paper_has_two_rows_paid_and_given_back(caller, monkeypatch):
    eng, owner = caller
    number = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "1", "rate": "21.60"}])
    hooli, clearing = _party_id(eng, "Hooli"), _account_id(eng, "1195")
    _, posted = _collect(eng, owner, monkeypatch, [{
        "customer_id": hooli, "amount": "21.60", "currency": "USD", "date": "2026-11-15",
        "account_id": clearing, "mode": "invoice", "invoice": number}])
    pay = posted["data"]["payments"][0]["number"]
    _repay(eng, owner, monkeypatch, [{"payment": pay, "amount": "10.80", "currency": "USD",
                                      "date": "2026-11-16", "account_id": clearing}])
    out = _read(eng, owner, "get_invoice_document", {"invoice": number}, "2026-11-16")
    assert "Paid 21.60. Given back 10.80. Outstanding 10.80." in out["text"], out["text"]
    assert [(a["what"], a["value"]) for a in out["amounts"]] == [
        ("total", "21.60"), ("paid", "21.60"), ("given_back", "10.80"), ("outstanding", "10.80")]
    html = _read(eng, owner, "get_invoice_document", {"invoice": number, "format": "html"}, "2026-11-16")
    assert "<p>Paid 21.60.</p><p>Given back 10.80.</p><p>Outstanding 10.80.</p>" in html["data"]["html"]
    assert "paid 21.60 USD, given back 10.80 USD, outstanding 10.80 USD" in html["text"], html["text"]
    assert [a["what"] for a in html["amounts"]] == ["total", "paid", "given_back", "outstanding"]

    def lines(ctx):
        return core_pdf._totals_lines(to_document_model(get_invoice_model(ctx, number)))

    shown = _ctx_read(eng, "2026-11-16", lines)
    assert shown[-3:] == ["Paid: 21.60 USD", "Given back: 10.80 USD", "Amount due: 10.80 USD"]


def test_a_reminder_says_paid_from_the_payments_and_not_from_the_total_less_what_is_owed(caller, monkeypatch):
    eng, owner = caller
    with eng.begin() as conn:
        conn.execute(update(m.party).where(m.party.c.name == "Hooli").values(email="ap@hooli.example"))
    _play(eng, owner, "set_reminder_plan", {"steps": [3, 7, 14]}, monkeypatch, "2026-11-01")
    number = _invoice_for(eng, owner, monkeypatch, "Hooli",
                          [{"item": "Support", "quantity": "10", "rate": "10.00"}])
    _, paid = _play(eng, owner, "record_payment", {"invoice": number, "amount": "20.00", "account": "1100"},
                    monkeypatch, "2026-11-12")
    card = door.act(eng, "create_credit_note", {"invoice": number, "items": [
        {"item": "Support", "quantity": "3"}]}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"

    listed = _read(eng, owner, "list_due_reminders", {"date": "2026-12-20"}, "2026-12-20")
    row = [r for r in listed["data"]["rows"] if r["invoice"] == number]
    assert [(r["total"], r["paid"], r["outstanding"]) for r in row] == [("100.00", "20.00", "50.00")], listed
    assert "paid 20.00, still to pay 50.00" in listed["text"], listed["text"]
    assert [(a["what"], a["value"]) for a in listed["amounts"] if a["of"] == number] == [
        ("total", "100.00"), ("paid", "20.00"), ("outstanding", "50.00")]

    # The send card and the mail read the same figure through `_paid`.
    def paid_of(ctx):
        inv = [i for i, _ in reminders._open_invoices(ctx) if i["number"] == number][0]
        return reminders._paid(ctx, inv)

    assert _ctx_read(eng, "2026-12-20", paid_of) == D("20.00")


def test_the_export_status_counts_money_given_back_as_not_kept(caller, monkeypatch):
    eng, owner = caller
    number = _invoice_for(eng, owner, monkeypatch, "Hooli",
                          [{"item": "Support", "quantity": "1", "rate": "100.00"}])
    _play(eng, owner, "record_payment", {"invoice": number, "amount": "100.00", "account": "1100"},
          monkeypatch, "2026-11-12")
    _play(eng, owner, "create_credit_note", {"invoice": number, "everything": True, "refund_from": "1100"},
          monkeypatch, "2026-11-13")
    day = date(2026, 11, 13)
    exported = _ctx_read(eng, "2026-11-20", lambda ctx: ef._invoices(ctx, START, day)[1])
    # 100.00 paid and 100.00 given back: nothing is kept, the whole invoice is credited, not "paid".
    assert [(r["status"], r["outstanding"]) for r in exported if r["number"] == number] == [
        ("credited", "0.00")]
