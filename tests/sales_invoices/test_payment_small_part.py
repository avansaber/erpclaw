"""record_payment: a warning when the money pays less than one tenth of what is open on the invoices it pays, a
question when no amount was said, and a clearing account taken when the owner names it.

Through door.act and door.approve on made-up books with the test mark, so the card's amounts are checked against
its strings. Every figure is this file's own.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

CUSTOMER = "Bright Dental"
TODAY = "2026-11-15"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch, tmp_path):
    """Harbor Dental Supply in USD, one customer and one item priced 1.00, EUR rates on two days."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Harbor Dental Supply", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _play(eng, owner, "add_customer", {"name": CUSTOMER})
        _play(eng, owner, "add_item", {"name": "Cleaning", "price": "1.00", "unit": "each", "kind": "service"})
        for rate, day in (("1.10", "2026-11-01"), ("1.20", "2026-11-10")):
            _play(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": rate, "date": day})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _invoice(eng, owner, total, **fields) -> str:
    """An invoice of `total` units of Cleaning at 1.00: its total is `total`."""
    line = {"item": "Cleaning", "quantity": total, **({"rate": "1.00"} if "currency" in fields else {})}
    posted = _play(eng, owner, "create_invoice", {"customer": CUSTOMER, "items": [line], **fields})
    return posted["data"]["number"]


def _small(card) -> list[str]:
    return [w for w in card["warnings"] if "that is open on" in w]


def test_one_unit_of_a_large_invoice_warns_and_posts(books):
    eng, owner = books
    number = _invoice(eng, owner, "3700.00")
    card = door.act(eng, "record_payment", {"customer": CUSTOMER, "amount": "1.00"}, owner)
    assert card["kind"] == "card", card
    assert _small(card) == [f"This pays 1.00 of the 3,700.00 that is open on {number}. 3,699.00 stays open."]
    # the card after the Yes is made again from the same plan, so it posts as shown
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"


def test_a_real_part_payment_does_not_warn(books):
    eng, owner = books
    _invoice(eng, owner, "2600.00")
    card = door.act(eng, "record_payment", {"customer": CUSTOMER, "amount": "800.00"}, owner)
    assert card["kind"] == "card", card
    assert _small(card) == []


def test_the_tenth_itself_does_not_warn_and_a_cent_less_does(books):
    eng, owner = books
    number = _invoice(eng, owner, "2600.00")
    card = door.act(eng, "record_payment", {"customer": CUSTOMER, "amount": "260.00"}, owner)
    assert card["kind"] == "card", card
    assert _small(card) == []
    card = door.act(eng, "record_payment", {"customer": CUSTOMER, "amount": "259.99"}, owner)
    assert card["kind"] == "card", card
    assert _small(card) == [f"This pays 259.99 of the 2,600.00 that is open on {number}. 2,340.01 stays open."]


def test_the_whole_payment_is_compared_with_every_invoice_it_pays(books):
    eng, owner = books
    _invoice(eng, owner, "10.00")
    _invoice(eng, owner, "5000.00")
    card = door.act(eng, "record_payment", {"customer": CUSTOMER, "amount": "20.00", "oldest_first": True}, owner)
    assert card["kind"] == "card", card
    assert _small(card) == ["This pays 20.00 of the 5,010.00 that is open on 2 invoices. 4,990.00 stays open."]


def test_a_payment_in_another_currency_compares_in_that_currency(books):
    eng, owner = books
    number = _invoice(eng, owner, "1800.00", currency="EUR", date="2026-11-01")
    card = door.act(eng, "record_payment", {"invoice": number, "amount": "150.00"}, owner)
    assert card["kind"] == "card", card
    assert _small(card) == [f"This pays 150.00 EUR of the 1,800.00 EUR that is open on {number}. "
                            "1,650.00 EUR stays open."]
    card = door.act(eng, "record_payment", {"invoice": number, "amount": "180.00"}, owner)
    assert card["kind"] == "card", card
    assert _small(card) == []


def test_no_amount_with_one_open_invoice_asks_and_offers_all_of_it(books):
    eng, owner = books
    number = _invoice(eng, owner, "3700.00")
    refused = door.act(eng, "record_payment", {"customer": CUSTOMER}, owner)
    assert refused["kind"] == "refusal", refused
    assert (refused["code"], refused["field"]) == ("amount_missing", "amount")
    assert refused["text"] == f"How much did {CUSTOMER} pay? {number} is open with 3,700.00 USD."
    assert refused["choices"] == [{"label": "All of it: 3,700.00 USD",
                                   "fields": {"amount": "3700.00", "invoice": number}}]
    card = door.act(eng, "record_payment", {"customer": CUSTOMER, **refused["choices"][0]["fields"]}, owner)
    assert card["kind"] == "card", card
    assert _small(card) == []


def test_no_amount_for_a_named_invoice_in_another_currency_offers_its_currency(books):
    eng, owner = books
    number = _invoice(eng, owner, "1800.00", currency="EUR", date="2026-11-01")
    fields = {"invoice": number, "currency": "USD"}
    refused = door.act(eng, "record_payment", fields, owner)
    assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "amount_missing", "amount"), refused
    assert refused["choices"] == [{"label": "All of it: 1,800.00 EUR",
                                   "fields": {"amount": "1800.00", "invoice": number, "currency": "EUR"}}]
    # the choice taken over the fields of the request makes a card
    card = door.act(eng, "record_payment", {**fields, **refused["choices"][0]["fields"]}, owner)
    assert card["kind"] == "card", card


def test_no_amount_with_three_open_invoices_names_the_oldest_and_the_sum(books):
    eng, owner = books
    first = _invoice(eng, owner, "400.00", date="2026-11-02")
    _invoice(eng, owner, "1200.00", date="2026-11-03")
    _invoice(eng, owner, "2300.00", date="2026-11-04")
    refused = door.act(eng, "record_payment", {"customer": CUSTOMER}, owner)
    assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "amount_missing", "amount"), refused
    assert refused["text"] == (f"How much did {CUSTOMER} pay? 3 invoices are open, 3,900.00 USD in all. "
                               f"The oldest is {first} with 400.00.")
    assert refused["choices"] == [
        {"label": f"The oldest: {first}, 400.00 USD", "fields": {"amount": "400.00", "invoice": first}},
        {"label": "All of it: 3,900.00 USD", "fields": {"amount": "3900.00", "oldest_first": True}}]
    card = door.act(eng, "record_payment", {"customer": CUSTOMER, **refused["choices"][1]["fields"]}, owner)
    assert card["kind"] == "card", card


def test_no_amount_and_no_open_invoice_asks_without_a_choice(books):
    eng, owner = books
    refused = door.act(eng, "record_payment", {"customer": CUSTOMER}, owner)
    assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "amount_missing", "amount"), refused
    assert refused["text"] == f"{CUSTOMER} has no open invoice. How much did they pay?"
    assert refused["choices"] == []


def test_no_amount_with_only_a_later_invoice_still_asks_as_the_payment_becomes_credit(books):
    eng, owner = books
    _invoice(eng, owner, "700.00", date="2026-11-10")
    refused = door.act(eng, "record_payment", {"customer": CUSTOMER, "date": "2026-11-05"}, owner)
    assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "amount_missing", "amount"), refused
    assert refused["text"] == (f"How much did {CUSTOMER} pay? No open invoice of theirs can take a payment in USD "
                               "on 2026-11-05.")
    assert refused["choices"] == []
    card = door.act(eng, "record_payment", {"customer": CUSTOMER, "date": "2026-11-05", "amount": "70.00"}, owner)
    assert card["kind"] == "card", card


def test_no_amount_for_a_named_later_invoice_refuses_at_once(books):
    eng, owner = books
    number = _invoice(eng, owner, "700.00", date="2026-11-10")
    refused = door.act(eng, "record_payment", {"invoice": number, "date": "2026-11-05"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "payment_before_invoice"), refused
    assert refused["text"] == f"A payment received on 05 Nov 2026 can't settle {number}, dated 10 Nov 2026."
    assert refused["choices"] == []


def test_no_amount_on_a_future_day_refuses_at_once(books):
    eng, owner = books
    _invoice(eng, owner, "700.00")
    refused = door.act(eng, "record_payment", {"customer": CUSTOMER, "date": "2026-11-20"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "future_date"), refused
    assert refused["text"] == "A payment can't be dated in the future."


def _clearing(eng, owner):
    _play(eng, owner, "add_account", {"name": "Card Settlement", "parent": "1000", "number": "1175"})
    _play(eng, owner, "change_account", {"account": "1175", "role": "provider_clearing"})


def test_a_named_clearing_account_takes_a_customer_payment(books):
    eng, owner = books
    _clearing(eng, owner)
    _invoice(eng, owner, "315.00")
    card = door.act(eng, "record_payment", {"customer": CUSTOMER, "amount": "315.00", "account": "1175"}, owner)
    assert card["kind"] == "card", card
    assert {r["label"]: r["value"] for r in card["rows"]}["Account"] == "1175 Card Settlement"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with eng.connect() as conn:
        clearing = conn.execute(select(m.account.c.id).where(m.account.c.number == "1175")).scalar_one()
        debits = conn.execute(select(m.ledger_entry.c.functional_debit).where(
            m.ledger_entry.c.account_id == clearing)).scalars().all()
    assert [str(d) for d in debits] == ["315.00"]


def test_a_clearing_account_is_never_the_default_and_never_offered_for_a_name_not_found(books):
    eng, owner = books
    _clearing(eng, owner)
    _invoice(eng, owner, "315.00")
    card = door.act(eng, "record_payment", {"customer": CUSTOMER, "amount": "315.00"}, owner)
    assert card["kind"] == "card", card
    assert {r["label"]: r["value"] for r in card["rows"]}["Account"] != "1175 Card Settlement"
    refused = door.act(eng, "record_payment", {"customer": CUSTOMER, "amount": "315.00", "account": "Nowhere"},
                       owner)
    assert refused["code"] == "account_unknown", refused
    assert all("1175" not in choice["label"] for choice in refused["choices"])
