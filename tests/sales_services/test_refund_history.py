"""One history of an invoice, and every reader of what is paid, after each step.

Made-up books (Acme Services, USD): Hooli's invoice of 100.00 (1 x Support at 100.00, 10 Nov).
- 15 Nov: card payment PAY-1 of 100.00. Owes 0.00, paid.
- 16 Nov: the provider gives 50.00 back. Owes 50.00, partly paid. 50.00 is left to refund.
- 17 Nov: the bank takes PAY-1 back (undo of the payment). Owes 100.00 + 50.00 = 150.00, submitted: paid is -50.00.
- 18 Nov: Hooli pays 20.00 (PAY-2). Owes 130.00, submitted: paid is -30.00.
- 19 Nov: the refund is undone. Owes 80.00, partly paid: paid is 20.00.
- 20 Nov: Hooli pays the rest, 80.00 (PAY-3). Owes 0.00, paid.
After each step: what it owes and its word, what is paid on it, the refunds that stand on it, what is left to refund
of PAY-1, the refusal of the cancel that names what stands, the customer's line of the receivable, the receivable
of every past day in the ledger, and two previews of the newest standing payment: a refund of 10.00 on the invoice
(what it owes after and its word, as the payments app shows them; PAY-1 is refused once it bounced) and the credit
of the whole line with its money (it fits, or it is refused with what can go back: 50.00 after the refund, 0.00
while the invoice has paid -30.00, then 20.00 of PAY-2 and 80.00 of PAY-3).
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from erpclaw_core import door, ledger
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_sales import credit_services as cs
from erpclaw_sales import payment_services as ps
from erpclaw_sales import service as s

from sales_service_books import (_account_id, _collect, _invoice, _invoice_for, _party_id, _payment, _play,
                                 _repay, books, caller)

_ = (books, caller)
D = Decimal


def _readers(eng, number, pay):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        inv = _invoice(eng, number)
        receivable = ledger.account_by_number(ctx, "1200")["id"]
        return {"owes": inv["outstanding"], "status": inv["status"], "paid": s.paid_on(ctx, inv["id"]),
                "refunds": [r["number"] for r in s.live_refunds(ctx, inv["id"])],
                "left_to_refund": D(_payment(eng, pay)["amount"]) - ps._earlier_refunds(ctx, _payment(eng, pay)["id"]),
                "receivable": ledger.balance(ctx, receivable, ctx.today)}


def _would_refund(eng, number, pay, day):
    """What a refund of 10.00 of the payment on the invoice would do, as the refund preview answers it (the
    payments app shows its invoice, what it owes after and its word), and the credit of the whole line with its
    money from the payment: posted as it is, or refused with what is available."""
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        account = ledger.account_by_number(ctx, "1100")["id"]
        try:
            out = ps.preview_customer_refund(ctx, ps.CustomerRefundIn(
                payment=pay, amount={"value": "10.00", "currency": "USD"}, date=day, account_id=account,
                invoice=number))
            refund = (out["invoice"], out["owes_after"], out["status_after"])
        except Refusal as exc:
            refund = exc.code
        try:
            cs.preview_make_credit_note(ctx, cs.MakeCreditNoteIn(
                invoice=number, everything=True, date=day, operation_key="history-credit",
                refund={"payment": pay, "account_id": account}))
            credit = "fits"
        except Refusal as exc:
            credit = (exc.code, exc.data.get("available"))
        return refund, credit


def _on_days(eng):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        receivable = ledger.account_by_number(ctx, "1200")["id"]
        return [ledger.balance(ctx, receivable, date(2026, 11, day)) for day in range(14, 21)]


def _cancel(eng, owner, number):
    refused = door.act(eng, "cancel_invoice", {"invoice": number}, owner)
    assert refused["kind"] == "refusal", refused
    return refused["code"], refused["text"]


def test_paid_back_bounced_paid_undone_and_paid(caller, monkeypatch):
    eng, owner = caller
    number = _invoice_for(eng, owner, monkeypatch, "Hooli",
                          [{"item": "Support", "quantity": "1", "rate": "100.00"}])
    hooli, clearing = _party_id(eng, "Hooli"), _account_id(eng, "1195")
    _, posted = _collect(eng, owner, monkeypatch, [{
        "customer_id": hooli, "amount": "100.00", "currency": "USD", "date": "2026-11-15",
        "account_id": clearing, "mode": "invoice", "invoice": number}])
    pay = posted["data"]["payments"][0]["number"]
    assert _would_refund(eng, number, pay, date(2026, 11, 15)) == ((number, "10.00", "partly_paid"), "fits")
    assert _readers(eng, number, pay) == {"owes": D("0.00"), "status": "paid", "paid": D("100.00"), "refunds": [],
                                          "left_to_refund": D("100.00"), "receivable": D("0.00")}
    assert _cancel(eng, owner, number)[0] == "has_payments"

    _, posted = _repay(eng, owner, monkeypatch, [{"payment": pay, "amount": "50.00", "currency": "USD",
                                                  "date": "2026-11-16", "account_id": clearing}])
    refund = posted["data"]["refunds"][0]["refund_number"]
    assert _would_refund(eng, number, pay, date(2026, 11, 16)) == (
        (number, "60.00", "partly_paid"), ("refund_exceeds_payment", "50.00"))
    assert _readers(eng, number, pay) == {"owes": D("50.00"), "status": "partly_paid", "paid": D("50.00"),
                                          "refunds": [refund], "left_to_refund": D("50.00"),
                                          "receivable": D("50.00")}
    assert _cancel(eng, owner, number) == ("has_refunds", (
        f"{number} has money given back on it: {refund} (50.00) and payments applied: {pay}. Undo {refund} first "
        f"(\"reverse_refund {refund}\"), then reverse {pay}, then cancel the invoice."))

    _play(eng, owner, "reverse_payment", {"payment": pay}, monkeypatch, "2026-11-17")
    assert _would_refund(eng, number, pay, date(2026, 11, 17)) == ("already_reversed", ("already_reversed", None))
    assert _readers(eng, number, pay) == {"owes": D("150.00"), "status": "submitted", "paid": D("-50.00"),
                                          "refunds": [refund], "left_to_refund": D("50.00"),
                                          "receivable": D("150.00")}
    assert _cancel(eng, owner, number) == ("has_refunds", (
        f"{number} has money given back on it: {refund} (50.00). Undo {refund} first (\"reverse_refund {refund}\"), "
        "then cancel the invoice."))

    _, paid = _play(eng, owner, "record_payment", {"invoice": number, "amount": "20.00", "account": "1100"},
                    monkeypatch, "2026-11-18")
    second = paid["data"]["number"]
    assert _would_refund(eng, number, second, date(2026, 11, 18)) == (
        (number, "140.00", "submitted"), ("refund_exceeds_payment", "0.00"))
    assert _readers(eng, number, pay) == {"owes": D("130.00"), "status": "submitted", "paid": D("-30.00"),
                                          "refunds": [refund], "left_to_refund": D("50.00"),
                                          "receivable": D("130.00")}

    _play(eng, owner, "reverse_refund", {"refund": refund}, monkeypatch, "2026-11-19")
    assert _would_refund(eng, number, second, date(2026, 11, 19)) == (
        (number, "90.00", "partly_paid"), ("refund_exceeds_payment", "20.00"))
    assert _readers(eng, number, pay) == {"owes": D("80.00"), "status": "partly_paid", "paid": D("20.00"),
                                          "refunds": [], "left_to_refund": D("100.00"), "receivable": D("80.00")}
    assert _cancel(eng, owner, number) == ("has_payments", (
        f"{number} has payments applied: {second} (20.00). Reverse those first (\"reverse {second}\"), then cancel "
        "the invoice."))

    _, paid = _play(eng, owner, "record_payment", {"invoice": number, "amount": "80.00", "account": "1100"},
                    monkeypatch, "2026-11-20")
    third = paid["data"]["number"]
    assert _would_refund(eng, number, third, date(2026, 11, 20)) == (
        (number, "10.00", "partly_paid"), ("refund_exceeds_payment", "80.00"))
    assert _readers(eng, number, pay) == {"owes": D("0.00"), "status": "paid", "paid": D("100.00"), "refunds": [],
                                          "left_to_refund": D("100.00"), "receivable": D("0.00")}
    # The ledger of each past day: 100.00 owed from 10 Nov, paid 15 Nov, 50.00 back 16 Nov, the bounce 17 Nov,
    # 20.00 paid 18 Nov, the refund undone 19 Nov, the rest paid 20 Nov.
    assert _on_days(eng) == [D("100.00"), D("0.00"), D("50.00"), D("150.00"), D("130.00"), D("80.00"), D("0.00")]
