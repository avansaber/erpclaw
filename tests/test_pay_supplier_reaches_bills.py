"""pay_supplier with no named bill: the amount must reach bills. A payment can settle only the bills in its currency,
dated on or before its day and not on hold; an amount above what these owe together is refused before the card,
and nothing is saved. The amount question takes the same bills. A payment stored by older books with money that
reached no bill reverses whole, and entered again it settles the bills.

Through door.act and door.approve on made-up books with the test mark. Every name and figure is this file's own.
"""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup, supplier_payments
from erpclaw_core import models as m
from erpclaw_core.payable_tables import supplier_payable, supplier_payment, supplier_payment_allocation

SUPPLIER = "Larkspur Gravel Co"
TODAY = "2026-11-15"
EARLY, LATER = "2026-11-06", "2026-11-11"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Juniper Print Rooms", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _play(eng, owner, "add_supplier", {"name": SUPPLIER})
        for rate, day in (("1.10", "2026-11-01"), ("1.20", "2026-11-10")):
            _play(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": rate, "date": day})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _bill(eng, owner, amount, day, **fields) -> str:
    posted = _play(eng, owner, "record_bill", {"supplier": SUPPLIER, "date": day, **fields,
                                               "lines": [{"account": "6300", "amount": amount}]})
    return posted["data"]["number"]


def _no_bill(eng, owner, **fields) -> tuple[str, str]:
    """A bill on hold dated before the payment's day, and one dated after it."""
    held = _bill(eng, owner, "420.00", "2026-11-03", **fields)
    later = _bill(eng, owner, "910.00", LATER, **fields)
    _play(eng, owner, "hold_bill", {"bill": held})
    return held, later


def _partial(eng, owner, **fields) -> tuple[str, str, str]:
    """As above, with one more bill before the payment's day that owes less than the payment."""
    held = _bill(eng, owner, "420.00", "2026-11-03", **fields)
    small = _bill(eng, owner, "75.00", "2026-11-04", **fields)
    later = _bill(eng, owner, "910.00", LATER, **fields)
    _play(eng, owner, "hold_bill", {"bill": held})
    return held, small, later


def _payments(eng) -> int:
    with eng.connect() as conn:
        return conn.execute(select(func.count()).select_from(supplier_payment)).scalar_one()


def _outstanding(eng, number) -> Decimal:
    with eng.connect() as conn:
        return conn.execute(select(supplier_payable.c.outstanding).where(
            supplier_payable.c.source_number == number)).scalar_one()


def _owed_in_books(eng) -> Decimal:
    """What the payable account says is owed to the supplier, from its ledger lines."""
    le, a, party = m.ledger_entry, m.account, m.party
    with eng.connect() as conn:
        rows = conn.execute(select(le.c.functional_debit, le.c.functional_credit).join(
            a, a.c.id == le.c.account_id).join(party, party.c.id == le.c.party_id).where(
            a.c.account_type == "payable", party.c.name == SUPPLIER)).all()
    return sum((Decimal(credit) - Decimal(debit) for debit, credit in rows), Decimal(0))


def _owed_on_bills(eng) -> Decimal:
    with eng.connect() as conn:
        values = conn.execute(select(supplier_payable.c.outstanding).where(
            supplier_payable.c.status == "open")).scalars()
        return sum((Decimal(value) for value in values), Decimal(0))


def _refused(eng, owner, fields) -> dict:
    refused = door.act(eng, "pay_supplier", dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


def test_no_bill_the_payment_can_settle_is_refused_and_nothing_is_saved(books):
    eng, owner = books
    held, later = _no_bill(eng, owner)
    refused = _refused(eng, owner, {"supplier": SUPPLIER, "amount": "130.00", "pay_from": "1100", "date": EARLY})
    assert (refused["code"], refused["next_action"]) == ("payment_above_unheld", "release_bill"), refused
    assert refused["text"] == (f"{SUPPLIER} has no open bill that a payment on {EARLY} can settle: {held} is on "
                               "hold, and the others are dated later.")
    assert _payments(eng) == 0
    assert (_outstanding(eng, held), _outstanding(eng, later)) == (Decimal("420.00"), Decimal("910.00"))


def test_a_payment_above_the_bills_it_can_settle_is_refused(books):
    eng, owner = books
    held, small, later = _partial(eng, owner)
    refused = _refused(eng, owner, {"supplier": SUPPLIER, "amount": "130.00", "pay_from": "1100", "date": EARLY})
    assert (refused["code"], refused["next_action"]) == ("payment_above_unheld", "release_bill"), refused
    assert refused["text"] == (f"{SUPPLIER} is owed 75.00 on bills up to {EARLY} that are not on hold; the "
                               f"payment is 130.00. {held} is on hold.")
    assert _payments(eng) == 0
    assert _outstanding(eng, small) == Decimal("75.00")
    # what the bills can take still makes a card
    card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "75.00", "pay_from": "1100",
                                          "date": EARLY}, owner)
    assert card["kind"] == "card", card


def test_the_refusals_before_it_keep_their_words(books):
    eng, owner = books
    held, small, later = _partial(eng, owner)
    fields = {"supplier": SUPPLIER, "pay_from": "1100", "date": EARLY}
    refused = _refused(eng, owner, {**fields, "amount": "1000.00"})
    assert (refused["code"], refused["text"]) == (
        "payment_above_unheld", f"{SUPPLIER} is owed 1,405.00, of which 985.00 is not on hold; the payment is "
                                f"1,000.00. {held} is on hold.")
    refused = _refused(eng, owner, {**fields, "amount": "600.00"})
    assert (refused["code"], refused["text"]) == (
        "payment_above_eligible", f"{SUPPLIER} is owed 495.00 for deliveries up to {EARLY}, the payment's date; the "
                                  "payment is 600.00.")


def test_in_another_currency_both_payments_are_refused(books):
    eng, owner = books
    held, later = _no_bill(eng, owner, currency="EUR")
    fields = {"supplier": SUPPLIER, "amount": "130.00", "pay_from": "1100", "date": EARLY, "currency": "EUR"}
    refused = _refused(eng, owner, fields)
    assert refused["code"] == "payment_above_unheld", refused
    assert refused["text"] == (f"{SUPPLIER} has no open bill that a payment on {EARLY} can settle: {held} is on "
                               "hold, and the others are dated later.")
    small = _bill(eng, owner, "75.00", "2026-11-04", currency="EUR")
    refused = _refused(eng, owner, fields)
    assert refused["code"] == "payment_above_unheld", refused
    assert refused["text"] == (f"{SUPPLIER} is owed 75.00 on bills up to {EARLY} that are not on hold; the "
                               f"payment is 130.00. {held} is on hold.")
    assert _payments(eng) == 0
    assert _outstanding(eng, small) == Decimal("75.00")


def test_a_bill_in_another_currency_before_the_day_is_named_among_the_others(books):
    eng, owner = books
    held, later = _no_bill(eng, owner, currency="EUR")
    home = _bill(eng, owner, "60.00", "2026-11-02")
    refused = _refused(eng, owner, {"supplier": SUPPLIER, "amount": "130.00", "pay_from": "1100", "date": EARLY,
                                    "currency": "EUR"})
    assert (refused["code"], refused["next_action"]) == ("payment_above_unheld", "release_bill"), refused
    assert refused["text"] == (f"{SUPPLIER} has no open bill that a payment on {EARLY} can settle: {held} is on "
                               "hold, and the others are dated later or in another currency.")
    assert _payments(eng) == 0
    assert _outstanding(eng, home) == Decimal("60.00")


@pytest.mark.parametrize("currency", ["USD", "EUR"])
def test_the_same_payments_on_the_day_of_the_later_bill_post(books, currency):
    eng, owner = books
    held, small, later = _partial(eng, owner, currency=currency)
    fields = {"supplier": SUPPLIER, "amount": "130.00", "pay_from": "1100", "date": LATER, "currency": currency}
    _play(eng, owner, "pay_supplier", fields)
    assert [_outstanding(eng, n) for n in (held, small, later)] == [
        Decimal("420.00"), Decimal("0.00"), Decimal("855.00")]
    # with the small bill paid, a payment that reaches only the later bill posts as well
    _play(eng, owner, "pay_supplier", fields)
    assert [_outstanding(eng, n) for n in (held, small, later)] == [
        Decimal("420.00"), Decimal("0.00"), Decimal("725.00")]
    assert _payments(eng) == 2


def test_the_amount_question_offers_only_what_the_payment_takes(books):
    eng, owner = books
    held, small, later = _partial(eng, owner)
    fields = {"supplier": SUPPLIER, "pay_from": "1100", "date": EARLY}
    refused = _refused(eng, owner, fields)
    assert (refused["code"], refused["field"]) == ("amount_missing", "amount"), refused
    assert refused["text"] == f"How much was paid to {SUPPLIER}? {small} is open with 75.00 USD."
    assert refused["choices"] == [{"label": "All of it: 75.00 USD", "fields": {"amount": "75.00", "bills": [small]}}]
    # the same amount with no bill named is not refused either
    for chosen in (refused["choices"][0]["fields"], {"amount": "75.00"}):
        card = door.act(eng, "pay_supplier", {**fields, **chosen}, owner)
        assert card["kind"] == "card", card


def _statement(eng, owner, day: str) -> None:
    _play(eng, owner, "import_statement", {
        "account": "1100", "file_name": f"lines-{day}.csv",
        "content": f"date,amount,description,reference\n{day},-130.00,Larkspur gravel,LG-{day[-2:]}\n"})


def _line_entry(eng, owner, day: str) -> dict:
    return door.act(eng, "post_line_entry", {"account": "1100", "statement": f"lines-{day}.csv", "line_no": 1,
                                             "entry_kind": "payment", "party": SUPPLIER}, owner)


def test_a_payment_from_a_bank_statement_line(books):
    eng, owner = books
    held, small, later = _partial(eng, owner)
    _statement(eng, owner, EARLY)
    refused = _line_entry(eng, owner, EARLY)
    assert (refused["kind"], refused["code"]) == ("refusal", "payment_above_unheld"), refused
    assert refused["text"] == (f"{SUPPLIER} is owed 75.00 on bills up to {EARLY} that are not on hold; the "
                               f"payment is 130.00. {held} is on hold.")
    assert _payments(eng) == 0
    _statement(eng, owner, LATER)
    card = _line_entry(eng, owner, LATER)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert [_outstanding(eng, n) for n in (small, later)] == [Decimal("0.00"), Decimal("855.00")]


def test_a_stored_payment_that_reached_no_bill_reverses_and_entered_again_settles(books, monkeypatch):
    eng, owner = books
    held, small, later = _partial(eng, owner)
    # the payment as older books stored it: their plan had neither check
    with monkeypatch.context() as old:
        old.setattr(supplier_payments, "_check_reaches_bills", lambda *args: None, raising=False)
        old.setattr(supplier_payments, "_check_nothing_left", lambda *args: None, raising=False)
        number = _play(eng, owner, "pay_supplier", {"supplier": SUPPLIER, "amount": "130.00", "pay_from": "1100",
                                                    "date": EARLY})["data"]["number"]
    assert _outstanding(eng, small) == Decimal("0.00")
    assert (_owed_in_books(eng), _owed_on_bills(eng)) == (Decimal("1275.00"), Decimal("1330.00"))
    card = door.act(eng, "reverse_supplier_payment", {"payment": number, "date": TODAY}, owner)
    assert card["kind"] == "card", card
    assert [row["amounts"] for row in card["rows"] if row["label"] == "Reached no bill"] == [["55.00"]]
    reversed_ = door.approve(eng, card["card_id"], card["digest"], owner)
    assert reversed_["kind"] == "posted", reversed_
    assert (_owed_in_books(eng), _owed_on_bills(eng)) == (Decimal("1405.00"), Decimal("1405.00"))
    _play(eng, owner, "pay_supplier", {"supplier": SUPPLIER, "amount": "130.00", "pay_from": "1100", "date": LATER})
    assert [_outstanding(eng, n) for n in (held, small, later)] == [
        Decimal("420.00"), Decimal("0.00"), Decimal("855.00")]
    assert (_owed_in_books(eng), _owed_on_bills(eng)) == (Decimal("1275.00"), Decimal("1275.00"))


def test_a_stored_payment_with_no_bill_at_all_reverses(books, monkeypatch):
    eng, owner = books
    held, later = _no_bill(eng, owner)
    with monkeypatch.context() as old:
        old.setattr(supplier_payments, "_check_reaches_bills", lambda *args: None, raising=False)
        old.setattr(supplier_payments, "_check_nothing_left", lambda *args: None, raising=False)
        number = _play(eng, owner, "pay_supplier", {"supplier": SUPPLIER, "amount": "130.00", "pay_from": "1100",
                                                    "date": EARLY})["data"]["number"]
    assert (_owed_in_books(eng), _owed_on_bills(eng)) == (Decimal("1200.00"), Decimal("1330.00"))
    reversed_ = _play(eng, owner, "reverse_supplier_payment", {"payment": number, "date": TODAY})
    assert reversed_["text"] == f"Reversed {number} (130.00 USD) on {TODAY}. The original entries are kept."
    assert (_owed_in_books(eng), _owed_on_bills(eng)) == (Decimal("1330.00"), Decimal("1330.00"))
    _play(eng, owner, "pay_supplier", {"supplier": SUPPLIER, "amount": "130.00", "pay_from": "1100", "date": LATER})
    assert (_outstanding(eng, held), _outstanding(eng, later)) == (Decimal("420.00"), Decimal("780.00"))
    assert (_owed_in_books(eng), _owed_on_bills(eng)) == (Decimal("1200.00"), Decimal("1200.00"))


def _lines(eng, posting_id) -> list[tuple]:
    le = m.ledger_entry
    with eng.connect() as conn:
        rows = conn.execute(select(le.c.account_id, le.c.party_id, le.c.currency, le.c.debit, le.c.credit,
                                   le.c.functional_debit, le.c.functional_credit).where(
            le.c.posting_id == posting_id)).all()
    return sorted((a, p, c, Decimal(d), Decimal(cr), Decimal(fd), Decimal(fc)) for a, p, c, d, cr, fd, fc in rows)


@pytest.mark.parametrize("currency", ["USD", "EUR"])
def test_the_reversal_of_a_stored_short_payment_takes_back_exactly_what_was_posted(books, monkeypatch, currency):
    eng, owner = books
    held, small, later = _partial(eng, owner, currency=currency)
    owed_before_payment = _owed_in_books(eng)
    with monkeypatch.context() as old:
        old.setattr(supplier_payments, "_check_reaches_bills", lambda *args: None, raising=False)
        old.setattr(supplier_payments, "_check_nothing_left", lambda *args: None, raising=False)
        number = _play(eng, owner, "pay_supplier", {"supplier": SUPPLIER, "amount": "130.00", "pay_from": "1100",
                                                    "date": EARLY, "currency": currency})["data"]["number"]
    before = (_owed_in_books(eng), [_outstanding(eng, n) for n in (held, small, later)])
    card = door.act(eng, "reverse_supplier_payment", {"payment": number, "date": TODAY}, owner)
    assert card["kind"] == "card", card
    reversed_ = door.approve(eng, card["card_id"], card["digest"], owner)
    assert reversed_["kind"] == "posted", reversed_
    with eng.connect() as conn:
        original = conn.execute(select(m.posting.c.reverses_posting_id).where(
            m.posting.c.id == reversed_["data"]["posting_id"])).scalar_one()
    posted, taken_back = _lines(eng, original), _lines(eng, reversed_["data"]["posting_id"])
    # every posted line comes back with its debit and credit the other way round, and nothing more
    assert taken_back == sorted((a, p, c, cr, d, fc, fd) for a, p, c, d, cr, fd, fc in posted)
    assert before[1] == [Decimal("420.00"), Decimal("0.00"), Decimal("910.00")]
    assert [_outstanding(eng, n) for n in (held, small, later)] == [
        Decimal("420.00"), Decimal("75.00"), Decimal("910.00")]
    assert before[0] < owed_before_payment
    assert _owed_in_books(eng) == owed_before_payment


def test_a_stored_payment_with_allocations_above_its_amount_stays_refused(books):
    eng, owner = books
    held, small, later = _partial(eng, owner)
    other = _bill(eng, owner, "30.00", "2026-11-05")
    number = _play(eng, owner, "pay_supplier", {"supplier": SUPPLIER, "amount": "50.00", "pay_from": "1100",
                                                "date": EARLY, "bills": [small]})["data"]["number"]
    # damaged books: one more allocation that takes the allocations above the payment's amount
    pa, sp = supplier_payment_allocation, supplier_payable
    with eng.begin() as conn:
        row = dict(conn.execute(select(pa).join(supplier_payment, supplier_payment.c.id == pa.c.payment_id).where(
            supplier_payment.c.number == number)).mappings().one())
        target = conn.execute(select(sp.c.id).where(sp.c.source_number == other)).scalar_one()
        conn.execute(pa.insert().values({**row, "id": str(uuid.uuid4()), "payable_id": target,
                                         "amount": Decimal("20.00"), "functional_amount": Decimal("20.00")}))
    refused = door.act(eng, "reverse_supplier_payment", {"payment": number, "date": TODAY}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "payment_source"), refused
    assert refused["text"] == "A stored supplier payment does not equal all of its allocations."
    with eng.connect() as conn:
        assert conn.execute(select(supplier_payment.c.status).where(
            supplier_payment.c.number == number)).scalar_one() == "posted"
    assert [_outstanding(eng, n) for n in (small, other)] == [Decimal("25.00"), Decimal("30.00")]
