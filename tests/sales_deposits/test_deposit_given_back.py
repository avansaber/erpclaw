"""A deposit goes back as a whole, and a credit of the whole final invoice puts its deposit back.

A deposit that no final invoice takes off is credited as a whole, from its own account. A credit of all that is
left on a final invoice takes its deposit lines back as their exact mirror: the deposit stands on its account
again, and can then be given back. A credit of a part never touches a deposit line, and never comes to more than
the final still comes to. Each undo waits for the one that stands in its way. The sales figure and the income by
customer count nothing for a deposit, before and after it goes back. Fresh made-up books, through the door.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_sales import service as s
from erpclaw_sales import tables as t

from deposit_books import books  # noqa: F401 - the fixture
from deposit_books import (D, QUOTE, TODAY, act, approve, balance, convert, deposit, estimate, invoice,
                           invoice_lines, pay, play, posting, quote, read, refused, rows, tax_account)

NOVEMBER = {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-30"}
BACK = "2026-11-21"


def _sales(eng, owner, monkeypatch) -> D:
    value = read(eng, owner, "get_metric", {"metric": "sales", "period": dict(NOVEMBER)}, BACK,
                 monkeypatch)["data"]["value"]
    return D(value or "0.00")


def _income(eng, owner, monkeypatch) -> dict:
    data = read(eng, owner, "get_report", {"report": "income_by_customer", "period": dict(NOVEMBER)}, BACK,
                monkeypatch)["data"]
    return {r["customer"]: (r["invoiced"], r["credit_notes"], r["net"]) for r in data["rows"]}


def _credit(eng, owner, monkeypatch, number, **fields) -> tuple[dict, dict]:
    card = act(eng, owner, "create_credit_note", {"invoice": number, **fields}, BACK, monkeypatch)
    return card, approve(eng, owner, card)


def _note(eng, number) -> dict:
    with eng.connect() as conn:
        return dict(conn.execute(select(t.credit_note).where(t.credit_note.c.number == number)).mappings().one())


def _state(eng, number) -> tuple[D, str]:
    inv = invoice(eng, number)
    return inv["outstanding"], inv["status"]


# a deposit that no final takes off goes back as a whole, and a conversion then does not take it off
def test_a_deposit_goes_back_as_a_whole(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    deposit(eng, owner, monkeypatch, percent="20")
    pay(eng, owner, monkeypatch, "INV-2026-00001", "400.00", day="2026-11-18")
    assert _sales(eng, owner, monkeypatch) == D("0.00")

    no = refused(eng, owner, "create_credit_note",
                 {"invoice": "INV-2026-00001", "items": [{"line": 1, "amount": "100.00"}], "refund_from": "1100"},
                 BACK, monkeypatch)
    assert (no["code"], no["text"]) == ("deposit_part", "INV-2026-00001 is a deposit, and a deposit goes back as "
                                        "a whole. Credit everything on INV-2026-00001."), no

    card, posted = _credit(eng, owner, monkeypatch, "INV-2026-00001", everything=True, refund_from="1100")
    words = ("Deposit INV-2026-00001, 400.00, back from 2160 Customer Deposits. EST-2026-00001 will not take it "
             "off any more.")
    assert ("Deposit", words) in rows(card), rows(card)
    assert "Customer Deposits +400.00" in [b["text"] for b in card["books"]], card["books"]
    assert f"now has 0.00 USD outstanding. {words} Refund REF-2026-00001" in posted["text"], posted["text"]
    assert {"what": "deposit", "of": "INV-2026-00001", "value": "400.00", "currency": "USD"} in posted["amounts"], (
        posted["amounts"])
    note = _note(eng, "CN-2026-00001")
    assert posting(eng, "sales_credit_note", note["id"]) == [
        ("1200", "credit", D("400.00"), "Bright Dental"), ("2160", "debit", D("400.00"), None)]
    assert _state(eng, "INV-2026-00001") == (D("0.00"), "credited")
    assert balance(eng, "2160") == D("0.00")
    assert balance(eng, "1100") == D("0.00")  # the 400.00 came in and went back
    assert _sales(eng, owner, monkeypatch) == D("0.00")
    assert "Bright Dental" not in _income(eng, owner, monkeypatch)

    # a deposit given back is not taken off by the conversion, and the words of a discount name the credit
    _card, final = convert(eng, owner, monkeypatch, day=BACK)
    assert final["data"] == {"number": "INV-2026-00002", "total": "2000.00"}
    assert [ln["deposit_invoice_id"] for ln in invoice_lines(eng, invoice(eng, "INV-2026-00002")["id"])] == [None]
    no = refused(eng, owner, "apply_invoice_discount", {"invoice": "INV-2026-00001", "percent": 10}, BACK,
                 monkeypatch)
    assert no["text"] == "INV-2026-00001 is a deposit on EST-2026-00001. Credit it to give it back.", no


# a credit of the whole final puts its deposit back; then the deposit goes back; each undo waits for the other
def test_the_whole_final_goes_back_then_the_deposit(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    deposit(eng, owner, monkeypatch, percent="20")
    pay(eng, owner, monkeypatch, "INV-2026-00001", "400.00", day="2026-11-18")
    convert(eng, owner, monkeypatch)
    pay(eng, owner, monkeypatch, "INV-2026-00002", "1600.00", day="2026-11-20")
    assert _sales(eng, owner, monkeypatch) == D("2000.00")

    no = refused(eng, owner, "create_credit_note", {"invoice": "INV-2026-00001", "everything": True}, BACK,
                 monkeypatch)
    assert (no["code"], no["text"]) == (
        "deposit_netted", "INV-2026-00001 is a deposit that INV-2026-00002 takes off. Credit INV-2026-00002 as a "
                          "whole first; then INV-2026-00001 stands again and can be credited."), no
    no = refused(eng, owner, "create_credit_note",
                 {"invoice": "INV-2026-00002", "items": [{"line": 2}], "refund_from": "1100"}, BACK, monkeypatch)
    assert (no["code"], no["text"]) == (
        "credit_deposit_line", "Line 2 of INV-2026-00002 takes deposit INV-2026-00001 off, so it goes back only "
                               "with everything else on INV-2026-00002 in one credit note. Credit everything on "
                               "INV-2026-00002 to give it back."), no

    card, posted = _credit(eng, owner, monkeypatch, "INV-2026-00002", everything=True, refund_from="1100")
    stands = ("Deposit INV-2026-00001 stands again: 400.00 on 2160 Customer Deposits. Credit INV-2026-00001 to "
              "give it back.")
    assert ("Deposit", stands) in rows(card), rows(card)
    assert ("Credit", "Less deposit INV-2026-00001 -400.00, back to 2160 Customer Deposits.") in rows(card), rows(card)
    assert ("Total credit", "1,600.00 USD") in rows(card), rows(card)
    assert "Customer Deposits -400.00" in [b["text"] for b in card["books"]], card["books"]
    assert stands in posted["text"], posted["text"]
    whole = _note(eng, "CN-2026-00001")
    assert whole["total"] == D("1600.00")
    assert posting(eng, "sales_credit_note", whole["id"]) == [
        ("1200", "credit", D("1600.00"), "Bright Dental"), ("2160", "credit", D("400.00"), None),
        ("4130", "debit", D("2000.00"), None)]
    assert _state(eng, "INV-2026-00002") == (D("0.00"), "credited")
    assert balance(eng, "2160") == D("-400.00")  # the deposit stands on its account again
    paper = read(eng, owner, "get_invoice_document", {"invoice": "CN-2026-00001"}, BACK, monkeypatch)["text"]
    for line in ("1 x refit @ 2,000.00 = 2,000.00.", "1 x Less deposit INV-2026-00001 @ -400.00 = -400.00.",
                 "Total 1,600.00."):
        assert line in paper, paper
    assert _sales(eng, owner, monkeypatch) == D("0.00")
    assert _income(eng, owner, monkeypatch)["Bright Dental"] == ("2000.00", "2000.00", "0.00")
    assert estimate(eng)["status"] == "ordered"  # the quote does not take the deposit again

    # nothing more on the final; the deposit now goes back
    no = refused(eng, owner, "create_credit_note", {"invoice": "INV-2026-00002", "everything": True}, BACK,
                 monkeypatch)
    assert no["code"] == "nothing_to_credit", no
    _credit(eng, owner, monkeypatch, "INV-2026-00001", everything=True, refund_from="1100")
    assert _state(eng, "INV-2026-00001") == (D("0.00"), "credited")
    assert balance(eng, "2160") == D("0.00")
    assert balance(eng, "1100") == D("0.00")  # the customer got all 2,000.00 back, never more
    assert _sales(eng, owner, monkeypatch) == D("0.00")
    assert _income(eng, owner, monkeypatch)["Bright Dental"] == ("2000.00", "2000.00", "0.00")

    # the undo of the whole credit waits for the undo of the deposit's
    no = refused(eng, owner, "reverse_credit_note", {"credit_note": "CN-2026-00001"}, BACK, monkeypatch)
    assert (no["code"], no["text"]) == (
        "deposit_given_back", "Deposit INV-2026-00001 was given back by CN-2026-00002, so CN-2026-00001 can't take "
                              "it off INV-2026-00002 again. Undo CN-2026-00002 first."), no
    play(eng, owner, "reverse_credit_note", {"credit_note": "CN-2026-00002"}, BACK, monkeypatch)
    assert _state(eng, "INV-2026-00001") == (D("400.00"), "submitted")  # the money back stands: it owes again
    assert balance(eng, "2160") == D("-400.00")
    assert _sales(eng, owner, monkeypatch) == D("0.00")
    play(eng, owner, "reverse_credit_note", {"credit_note": "CN-2026-00001"}, BACK, monkeypatch)
    assert _state(eng, "INV-2026-00002") == (D("1600.00"), "submitted")
    assert balance(eng, "2160") == D("0.00")  # the final takes the deposit off again
    assert _sales(eng, owner, monkeypatch) == D("2000.00")
    no = refused(eng, owner, "create_credit_note", {"invoice": "INV-2026-00001", "everything": True}, BACK,
                 monkeypatch)
    assert no["code"] == "deposit_netted", no


# a part credit of a final stays within what it comes to; the rest of it must come to more than nothing
def test_a_part_of_a_final_stays_within_it(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch, items=[{"item": "Copper Wire", "quantity": "12", "rate": "10.00"}])
    deposit(eng, owner, monkeypatch, amount="50.00")
    convert(eng, owner, monkeypatch)
    assert invoice(eng, "INV-2026-00002")["total"] == D("70.00")

    no = refused(eng, owner, "create_credit_note",
                 {"invoice": "INV-2026-00002", "items": [{"item": "Copper Wire", "quantity": "8"}]}, BACK,
                 monkeypatch)
    assert (no["code"], no["text"]) == (
        "credit_over_final", "INV-2026-00002 comes to 70.00 USD still to credit after the deposit INV-2026-00001 "
                             "that it takes off, less than a credit of 80.00 USD. Credit everything on "
                             "INV-2026-00002, then invoice what stays."), no
    _credit(eng, owner, monkeypatch, "INV-2026-00002", items=[{"item": "Copper Wire", "quantity": "7"}])
    assert _state(eng, "INV-2026-00002") == (D("0.00"), "credited")
    no = refused(eng, owner, "create_credit_note", {"invoice": "INV-2026-00002", "everything": True}, BACK,
                 monkeypatch)
    assert (no["code"], no["text"]) == (
        "credit_rest_nothing", "What is left on INV-2026-00002 comes to 0.00 USD: the rest of its lines less the "
                               "deposit it takes off. A credit note must come to more than nothing. Undo "
                               "CN-2026-00001, then credit everything on INV-2026-00002 at once."), no

    play(eng, owner, "reverse_credit_note", {"credit_note": "CN-2026-00001"}, BACK, monkeypatch)
    _credit(eng, owner, monkeypatch, "INV-2026-00002", items=[{"item": "Copper Wire", "quantity": "2"}])
    # the rest of the goods takes the deposit off with it, though the deposit line was not named
    _card, posted = _credit(eng, owner, monkeypatch, "INV-2026-00002",
                            items=[{"item": "Copper Wire", "quantity": "10"}])
    assert posted["data"]["total"] == "50.00", posted["data"]
    no = refused(eng, owner, "reverse_credit_note", {"credit_note": "CN-2026-00002"}, BACK, monkeypatch)
    assert (no["code"], no["text"]) == (
        "whole_credit_stands", "CN-2026-00003 credits everything that was left on INV-2026-00002, with its "
                               "deposit. Undo CN-2026-00003 first."), no
    assert balance(eng, "2160") == D("-50.00")


# a final with a discount and a taxed deposit taken off: all its goods back give the exact amount
def test_all_goods_back_on_a_discounted_final_with_a_taxed_deposit(books, monkeypatch):
    eng, owner = books
    play(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"}, "2025-01-01", monkeypatch)
    vat = tax_account(eng, "VAT")
    quote(eng, owner, monkeypatch, items=[{"item": "Copper Wire", "quantity": "12"}])
    deposit(eng, owner, monkeypatch, amount="100.00", taxes=["VAT"])
    pay(eng, owner, monkeypatch, "INV-2026-00001", "120.00", day="2026-11-18")
    plain = s.create_invoice

    def discounted(*args, **kwargs):  # the engine's writer of the final, with a discount beside the deposit
        return plain(*args, **{**kwargs, "discount_amount": D("6.00")})

    monkeypatch.setattr(s, "create_invoice", discounted)
    _card, posted = convert(eng, owner, monkeypatch)
    monkeypatch.setattr(s, "create_invoice", plain)
    made = posted["data"]
    final = invoice(eng, made["number"])
    assert (final["total"], final["discount_amount"]) == (D("210.00"), D("6.00"))  # 336 - 6 - 100 - 20
    pay(eng, owner, monkeypatch, made["number"], "210.00", day="2026-11-20")
    before = {n: balance(eng, n) for n in ("2160", vat)}

    card, posted = _credit(eng, owner, monkeypatch, made["number"], everything=True, refund_from="1100")
    assert ("Total credit", "210.00 USD") in rows(card), rows(card)
    assert posted["data"]["total"] == "210.00", posted["data"]
    note = _note(eng, "CN-2026-00001")
    assert posting(eng, "sales_credit_note", note["id"]) == sorted([
        ("1200", "credit", D("210.00"), "Bright Dental"), ("2160", "credit", D("100.00"), None),
        ("4100", "debit", D("330.00"), None), (vat, "credit", D("20.00"), None)], key=lambda r: (r[0], r[1]))
    assert _state(eng, made["number"]) == (D("0.00"), "credited")
    assert (balance(eng, "2160"), balance(eng, vat)) == (before["2160"] - D("100.00"), before[vat] - D("20.00"))
    assert balance(eng, "4100") == D("0.00")
    assert balance(eng, "1200") == D("0.00")

    _credit(eng, owner, monkeypatch, "INV-2026-00001", everything=True, refund_from="1100")
    assert [balance(eng, n) for n in ("2160", vat, "4100", "1200", "1100")] == [D("0.00")] * 5


# a part credit of a final with a taxed deposit stays within what the final comes to with its tax
def test_a_part_of_a_final_with_a_taxed_deposit_stays_within_its_total(books, monkeypatch):
    eng, owner = books
    play(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"}, "2025-01-01", monkeypatch)
    quote(eng, owner, monkeypatch, items=[{"item": "Copper Wire", "quantity": "12", "rate": "10.00"}])
    deposit(eng, owner, monkeypatch, amount="50.00", taxes=["VAT"])
    pay(eng, owner, monkeypatch, "INV-2026-00001", "60.00", day="2026-11-18")
    convert(eng, owner, monkeypatch)
    assert invoice(eng, "INV-2026-00002")["total"] == D("60.00")  # 120 - 50 - 10
    pay(eng, owner, monkeypatch, "INV-2026-00002", "60.00", day="2026-11-20")

    for qty, credit in (("7", "70.00"), ("8", "80.00")):
        no = refused(eng, owner, "create_credit_note",
                     {"invoice": "INV-2026-00002", "items": [{"item": "Copper Wire", "quantity": qty}],
                      "refund_from": "1100"}, BACK, monkeypatch)
        assert (no["code"], no["text"]) == (
            "credit_over_final", "INV-2026-00002 comes to 60.00 USD still to credit after the deposit "
                                 f"INV-2026-00001 that it takes off, less than a credit of {credit} USD. Credit "
                                 "everything on INV-2026-00002, then invoice what stays."), no
    _card, posted = _credit(eng, owner, monkeypatch, "INV-2026-00002",
                            items=[{"item": "Copper Wire", "quantity": "6"}], refund_from="1100")
    assert posted["data"]["total"] == "60.00", posted["data"]
    assert _state(eng, "INV-2026-00002") == (D("0.00"), "credited")
    assert balance(eng, "1100") == D("60.00")  # 60.00 and 60.00 came in, 60.00 went back


# a whole credit of an unpaid final puts the deposit back; the deposit is then cancelled, so the undo is refused
def test_the_undo_of_a_whole_credit_waits_for_a_cancelled_deposit(books, monkeypatch):
    eng, owner = books
    quote(eng, owner, monkeypatch)
    deposit(eng, owner, monkeypatch, percent="20")
    convert(eng, owner, monkeypatch)
    _credit(eng, owner, monkeypatch, "INV-2026-00002", everything=True)
    assert _state(eng, "INV-2026-00002") == (D("0.00"), "credited")
    assert (balance(eng, "2160"), balance(eng, "1200")) == (D("-400.00"), D("400.00"))

    play(eng, owner, "cancel_invoice", {"invoice": "INV-2026-00001"}, BACK, monkeypatch)
    assert invoice(eng, "INV-2026-00001")["status"] == "cancelled"
    assert (balance(eng, "2160"), balance(eng, "1200")) == (D("0.00"), D("0.00"))
    assert _sales(eng, owner, monkeypatch) == D("0.00")

    no = refused(eng, owner, "reverse_credit_note", {"credit_note": "CN-2026-00001"}, BACK, monkeypatch)
    assert (no["code"], no["text"]) == (
        "deposit_cancelled", "Deposit INV-2026-00001 is cancelled, so CN-2026-00001 can't be undone: "
                             "INV-2026-00002 would take it off again. Make a new invoice for what is sold instead."), no
    assert _state(eng, "INV-2026-00002") == (D("0.00"), "credited")
    assert (balance(eng, "2160"), balance(eng, "1200")) == (D("0.00"), D("0.00"))


# part credits that use up a final with a taxed deposit leave nothing for the rest: its credit is refused, with a step
def test_the_rest_of_a_final_with_a_taxed_deposit_must_come_to_more_than_nothing(books, monkeypatch):
    eng, owner = books
    play(eng, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"}, "2025-01-01", monkeypatch)
    quote(eng, owner, monkeypatch, items=[{"item": "Copper Wire", "quantity": "12", "rate": "10.00"}])
    deposit(eng, owner, monkeypatch, amount="50.00", taxes=["VAT"])
    convert(eng, owner, monkeypatch)
    assert invoice(eng, "INV-2026-00002")["total"] == D("60.00")  # 120 - 50 - 10
    for _ in range(2):
        _credit(eng, owner, monkeypatch, "INV-2026-00002", items=[{"item": "Copper Wire", "quantity": "3"}])
    assert _state(eng, "INV-2026-00002") == (D("0.00"), "credited")

    # the rest is 60.00 of goods less the deposit line 50.00, and less the deposit's 10.00 of tax: nothing
    no = refused(eng, owner, "create_credit_note", {"invoice": "INV-2026-00002", "everything": True}, BACK,
                 monkeypatch)
    assert (no["code"], no["text"]) == (
        "credit_rest_nothing", "What is left on INV-2026-00002 comes to 0.00 USD: the rest of its lines less the "
                               "deposit it takes off. A credit note must come to more than nothing. Undo "
                               "CN-2026-00001, then credit everything on INV-2026-00002 at once."), no
    assert balance(eng, "2160") == D("0.00")  # the final still takes the deposit off

    # the step that it names works
    play(eng, owner, "reverse_credit_note", {"credit_note": "CN-2026-00001"}, BACK, monkeypatch)
    _card, posted = _credit(eng, owner, monkeypatch, "INV-2026-00002", everything=True)
    assert posted["data"]["total"] == "30.00", posted["data"]
    assert _state(eng, "INV-2026-00002") == (D("0.00"), "credited")
    assert (balance(eng, "2160"), balance(eng, "1200")) == (D("-50.00"), D("60.00"))  # the deposit stands again
