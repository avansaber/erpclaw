"""A supplier with very many open bills can be paid: a named bill, an amount put on the oldest bills first, and a
payment too long for one card, which says how many bills fit and is followed to the end by exact figures. A
second company with its own bills is never touched."""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal

import pytest
from sqlalchemy import event, func, select

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core import supplier_payments as sp
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.payable_tables import supplier_payable, supplier_payment, supplier_payment_allocation
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company
from erpclaw_sales import service as sales_service
from erpclaw_sales import tables as sales
from tests.purchases import test_taxed_takeover as takeover

D = Decimal
SUPPLIER = "Harbor Paper Supply"
BILLS = 203
EARLY, LATE = "2026-10-01", "2026-10-20"
PAY_DAY = "2026-10-26"


def propose(engine, contract, args, company_id=None):
    return approvals.propose(engine, REGISTRY.contracts[contract], args, company_id=company_id)


def approve(engine, card):
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return out


def run(engine, contract, args, company_id=None):
    card = propose(engine, contract, args, company_id)
    assert card.status == "card", card.text
    return approve(engine, card)


def pay(amount, **fields):
    return {"supplier": SUPPLIER, "amount": amount, "pay_from": "1100", "date": PAY_DAY, **fields}


def refused(engine, args, company_id=None) -> Refusal:
    with pytest.raises(Refusal) as caught:
        propose(engine, "pay_supplier", args, company_id)
    return caught.value


def amounts_of(count) -> list[Decimal]:
    """A different amount for each bill, so a figure names its bills."""
    return [D("10.00") + D(k) / 100 for k in range(count)]


def record_bills(engine, amounts, company_id=None, **fields) -> list[tuple[str, Decimal]]:
    """One bill for each amount, the last three dated before the rest; (number, amount) oldest first."""
    run(engine, "add_supplier", {"name": SUPPLIER}, company_id)
    made = []
    for k, amount in enumerate(amounts):
        day = EARLY if k >= len(amounts) - 3 else LATE
        out = run(engine, "record_bill", {"supplier": SUPPLIER, "date": day,
                                          "lines": [{"account": "6300", "amount": str(amount)}], **fields},
                  company_id)
        made.append((day, out.data["number"], amount))
    return [(number, amount) for _, number, amount in sorted(made)]


def state(engine, company_id=None, supplier=SUPPLIER) -> dict:
    """What the books hold: each bill, what the supplier is owed on the payable account, and the bank."""
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=company_id)
        supplier_id = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.name == supplier)).scalar_one()
        items = {r["source_number"]: (r["status"], r["outstanding"]) for r in conn.execute(select(
            supplier_payable).where(supplier_payable.c.company_id == ctx.company_id,
                                    supplier_payable.c.supplier_id == supplier_id)).mappings()}
        entries = conn.execute(select(m.ledger_entry.c.account_id, m.ledger_entry.c.party_id,
                                      m.ledger_entry.c.functional_debit.label("debit"),
                                      m.ledger_entry.c.functional_credit.label("credit")).where(
            m.ledger_entry.c.company_id == ctx.company_id)).all()
        bank_id = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == ctx.company_id, m.account.c.number == "1100")).scalar_one()
        return {
            "items": items,
            "owed": sum((e.credit - e.debit for e in entries if e.party_id == supplier_id), D(0)),
            "bank": sum((e.debit - e.credit for e in entries if e.account_id == bank_id), D(0)),
            "payments": conn.execute(select(func.count()).select_from(supplier_payment).where(
                supplier_payment.c.company_id == ctx.company_id)).scalar_one()}


def applied(card) -> list[tuple[str, str]]:
    return [(label.removeprefix("Applied to "), value)
            for label, value in card.card["lines"] if label.startswith("Applied to ")]


def line(card, label) -> str:
    return dict(card.card["lines"])[label]


def money(value: Decimal) -> str:
    return f"{value:,.2f}"


def follow(engine, args, company_id=None) -> list[list[tuple[str, str]]]:
    """Pay `args` the way each refusal offers, then the rest, until the whole amount is paid."""
    left, paid = D(args["amount"]), []
    while left:
        try:
            card = propose(engine, "pay_supplier", {**args, "amount": str(left)}, company_id)
        except Refusal as refusal:
            assert refusal.code == "payment_bills_limit", refusal.message
            step = D(refusal.data["choices"][0]["ref"]["amount"])
            assert 0 < step < left
            card = propose(engine, "pay_supplier", {**args, "amount": str(step)}, company_id)
        else:
            step = left
        assert card.status == "card", card.text
        assert len(applied(card)) == len(set(applied(card)))
        approve(engine, card)
        paid.append(applied(card))
        left -= step
    return paid


def test_a_named_bill_and_an_amount_with_very_many_bills_open(engine):
    bills = record_bills(engine, amounts_of(BILLS))
    total = sum(amount for _, amount in bills)
    before = state(engine)
    assert before["owed"] == total

    # one named bill, far from the oldest
    number, amount = bills[150]
    card = propose(engine, "pay_supplier", pay(str(amount), bills=[number]))
    assert card.status == "card", card.text
    assert applied(card) == [(number, f"{money(amount)} of {money(amount)} owed; 0.00 remains")]
    assert line(card, "Total still owed") == money(total - amount)
    approve(engine, card)
    after = state(engine)
    assert after["items"][number] == ("paid", D("0.00"))
    assert [n for n, (status, _) in after["items"].items() if status == "paid"] == [number]
    assert after["owed"] == total - amount
    assert after["bank"] == before["bank"] - amount

    # an amount with no bill named: the oldest first, the three early bills before the rest
    oldest = [b for b in bills if b[0] != number][:4]
    part = D("5.00")
    sent = sum(amount for _, amount in oldest[:3]) + part
    card = propose(engine, "pay_supplier", pay(str(sent)))
    assert card.status == "card", card.text
    assert [n for n, _ in applied(card)] == [n for n, _ in oldest]
    assert applied(card)[-1][1] == (f"{money(part)} of {money(oldest[3][1])} owed; "
                                    f"{money(oldest[3][1] - part)} remains")
    assert line(card, "Total still owed") == money(total - amount - sent)
    approve(engine, card)
    end = state(engine)
    assert [end["items"][n] for n, _ in oldest] == [("paid", D("0.00"))] * 3 + [("open", oldest[3][1] - part)]
    assert end["owed"] == total - amount - sent
    assert end["bank"] == before["bank"] - amount - sent


def test_too_many_bills_for_one_card_says_the_way_on_and_it_ends_paid(engine):
    bills = record_bills(engine, amounts_of(BILLS))
    total = sum(amount for _, amount in bills)
    before = state(engine)

    refusal = refused(engine, pay(str(total)))
    assert refusal.code == "payment_bills_limit", refusal.message
    fits, step = (int(re.search(r"at most (\d+) of them", refusal.message).group(1)),
                  D(refusal.data["choices"][0]["ref"]["amount"]))
    assert 50 < fits < 100
    assert step == sum(amount for _, amount in bills[:fits])
    for text in (f"{BILLS} bills", f"oldest {fits}", money(step), money(total - step), bills[0][0],
                 bills[fits - 1][0], "Nothing was saved."):
        assert text in refusal.message
    assert state(engine) == before

    # naming all of them, more than 200, reaches the same way on
    named = refused(engine, pay(str(total), bills=[number for number, _ in bills]))
    assert named.code == "payment_bills_limit", named.message
    assert named.data["choices"][0]["ref"] == {"amount": str(step), "bills": [n for n, _ in bills[:fits]]}

    paid = follow(engine, pay(str(total)))
    assert [number for card in paid for number, _ in card] == [number for number, _ in bills]
    assert len(paid[0]) == fits
    end = state(engine)
    assert set(end["items"].values()) == {("paid", D("0.00"))}
    assert len(end["items"]) == BILLS
    assert end["owed"] == 0
    assert end["bank"] == before["bank"] - total
    assert end["payments"] == len(paid)
    with engine.connect() as conn:
        allocations = conn.execute(select(supplier_payment_allocation.c.amount)).scalars().all()
    assert len(allocations) == BILLS and sum(allocations) == total

    # the longest card can also be undone, with a reason
    with engine.connect() as conn:
        number = conn.execute(select(supplier_payment.c.number).order_by(supplier_payment.c.number)
                              .limit(1)).scalar_one()
    run(engine, "reverse_supplier_payment", {"payment": number, "reason": "not sent"})
    assert state(engine)["owed"] == step


def test_one_payment_over_105_bills_offers_the_way_on_named_or_not(engine):
    bills = record_bills(engine, amounts_of(105))
    total = sum(amount for _, amount in bills)
    refusal = refused(engine, pay(str(total)))
    assert refusal.code == "payment_bills_limit", refusal.message
    named = refused(engine, pay(str(total), bills=[n for n, _ in bills]))
    assert named.code == "payment_bills_limit", named.message
    ref = named.data["choices"][0]["ref"]
    assert ref["bills"] == [n for n, _ in bills[:len(ref["bills"])]]
    assert D(ref["amount"]) == sum(a for _, a in bills[:len(ref["bills"])])
    run(engine, "pay_supplier", pay(ref["amount"], bills=ref["bills"]))
    follow(engine, pay(str(total - D(ref["amount"]))))
    end = state(engine)
    assert end["owed"] == 0 and set(end["items"].values()) == {("paid", D("0.00"))}


def test_named_bills_that_cannot_be_paid_as_said_are_refused(engine):
    bills = record_bills(engine, amounts_of(BILLS))
    (first, a), (second, b), (third, c) = bills[40], bills[41], bills[42]

    assert refused(engine, pay("1.00", bills=["BILL-2026-99999"])).code == "bill_unknown"
    above = refused(engine, pay(str(a + D("0.01")), bills=[first]))
    assert above.code == "payment_above_named" and money(a) in above.message
    short = refused(engine, pay(str(a), bills=[second, first]))
    assert short.code == "named_bill_unpaid" and second in short.message
    early = refused(engine, pay(str(a), bills=[first], date="2026-10-19"))
    assert early.code == "payment_before_bill" and first in early.message
    for number, _ in bills[:24]:
        run(engine, "hold_bill", {"bill": number})

    run(engine, "hold_bill", {"bill": third})
    held = refused(engine, pay(str(c), bills=[third]))
    assert held.code == "bills_on_hold" and third in held.message

    # very many held bills are one line with their count and sum, so the card can still be made
    fourth, d = bills[24]
    held_card = propose(engine, "pay_supplier", pay(str(d)))
    assert held_card.status == "card", held_card.text
    assert [n for n, _ in applied(held_card)] == [fourth]
    held_sum = sum(amount for _, amount in bills[:24]) + c
    assert line(held_card, "Skipped on hold").startswith(f"25 bills, {money(held_sum)} in all")

    # two named bills, given newest first: paid oldest first
    card = propose(engine, "pay_supplier", pay(str(a + D("1.00")), bills=[second.lower(), first]))
    assert [n for n, _ in applied(card)] == [first, second]
    assert applied(card)[1][1].endswith(f"{money(b - D('1.00'))} remains")
    approve(engine, card)
    end = state(engine)
    assert end["items"][first] == ("paid", D("0.00"))
    assert end["items"][second] == ("open", b - D("1.00"))


def test_bills_in_another_currency_are_paid_the_same_way(engine):
    for day, rate in ((LATE, "1.10"), (PAY_DAY, "1.20")):
        run(engine, "set_exchange_rate", {"currency": "EUR", "rate": rate, "date": day})
    run(engine, "add_supplier", {"name": SUPPLIER})
    for _ in range(40):
        run(engine, "record_bill", {"supplier": SUPPLIER, "date": LATE, "currency": "EUR",
                                    "lines": [{"account": "6300", "amount": "10.00"}]})
    before = state(engine)
    assert before["owed"] == D("440.00")
    refusal = refused(engine, pay("400.00", currency="EUR"))
    assert refusal.code == "payment_bills_limit", refusal.message
    assert "EUR" in refusal.message
    paid = follow(engine, pay("400.00", currency="EUR"))
    assert sum(len(card) for card in paid) == 40
    end = state(engine)
    assert end["owed"] == 0 and set(end["items"].values()) == {("paid", D("0.00"))}
    assert end["bank"] == before["bank"] - D("480.00")  # 400 EUR at the payment day's rate


@pytest.mark.postgres_only("more than one company in one books file")
def test_a_second_company_with_its_own_bills_is_untouched(engine):
    with engine.connect() as conn:
        first_company = conn.execute(select(m.company.c.id)).scalar_one()
    second_company = create_company(engine, "Beta Traders")
    mine = record_bills(engine, amounts_of(BILLS), first_company)
    theirs = record_bills(engine, amounts_of(BILLS), second_company)
    before = state(engine, second_company)

    number, amount = mine[100]
    run(engine, "pay_supplier", pay(str(amount), bills=[number]), first_company)
    assert state(engine, second_company) == before

    total = sum(a for _, a in theirs)
    refusal = refused(engine, pay(str(total)), second_company)
    assert refusal.code == "payment_bills_limit", refusal.message
    mine_before = state(engine, first_company)
    follow(engine, pay(str(total)), second_company)
    end = state(engine, second_company)
    assert end["owed"] == 0 and end["bank"] == before["bank"] - total
    assert set(end["items"].values()) == {("paid", D("0.00"))}
    assert state(engine, first_company) == mine_before


CUSTOMER = "Northside Cafe"


def customer_state(engine) -> dict:
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        customer_id = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.name == CUSTOMER)).scalar_one()
        invoices = {r.number: (r.status, r.outstanding) for r in conn.execute(select(
            sales.invoice.c.number, sales.invoice.c.status, sales.invoice.c.outstanding).where(
            sales.invoice.c.customer_id == customer_id))}
        credit = conn.execute(select(sales.payment.c.unallocated).where(
            sales.payment.c.customer_id == customer_id, sales.payment.c.status == "submitted")).scalars().all()
        bank_id = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == ctx.company_id, m.account.c.number == "1100")).scalar_one()
        entries = conn.execute(select(m.ledger_entry.c.account_id, m.ledger_entry.c.party_id,
                                      m.ledger_entry.c.debit, m.ledger_entry.c.credit).where(
            m.ledger_entry.c.company_id == ctx.company_id)).all()
        return {"invoices": invoices, "credit": sum(credit, D(0)),
                "owes": sum((e.debit - e.credit for e in entries if e.party_id == customer_id), D(0)),
                "bank": sum((e.debit - e.credit for e in entries if e.account_id == bank_id), D(0))}


def follow_customer(engine, contract, code, args) -> list:
    """Do `args` the way each refusal offers, then the rest, until the whole amount is done."""
    left, cards = D(args["amount"]), []
    while left:
        try:
            card = propose(engine, contract, {**args, "amount": str(left)})
            step = left
        except Refusal as refusal:
            assert refusal.code == code, refusal.message
            step = D(refusal.data["choices"][0]["ref"]["amount"])
            assert 0 < step < left
            card = propose(engine, contract, {**args, "amount": str(step)})
        assert card.status == "card", card.text
        approve(engine, card)
        cards.append(card)
        left -= step
    return cards


def test_a_customer_paying_very_many_invoices_is_offered_the_way_on(engine):
    run(engine, "add_customer", {"name": CUSTOMER})
    made = []
    for amount in amounts_of(105):
        out = run(engine, "create_invoice", {"customer": CUSTOMER,
                                             "items": [{"item": "Copper Wire", "quantity": "1", "rate": str(amount)}]})
        made.append((out.data["number"], amount))
    total = sum(amount for _, amount in made)
    before = customer_state(engine)
    args = {"customer": CUSTOMER, "amount": str(total), "oldest_first": True, "account": "1100"}
    with pytest.raises(Refusal) as caught:
        propose(engine, "record_payment", args)
    refusal = caught.value
    assert refusal.code == "payment_invoices_limit", refusal.message
    ref = refusal.data["choices"][0]["ref"]
    fits = int(re.search(r"at most (\d+) of them", refusal.message).group(1))
    assert ref == {"amount": str(sum(a for _, a in made[:fits])), "oldest_first": True}
    for text in ("105 invoices", money(D(ref["amount"])), money(total - D(ref["amount"])), made[0][0],
                 made[fits - 1][0], "Nothing was saved."):
        assert text in refusal.message
    assert customer_state(engine) == before

    follow_customer(engine, "record_payment", "payment_invoices_limit", args)
    end = customer_state(engine)
    assert set(end["invoices"].values()) == {("paid", D("0.00"))} and len(end["invoices"]) == 105
    assert end["owes"] == 0 and end["credit"] == 0
    assert end["bank"] == before["bank"] + total
    with engine.connect() as conn:
        first = conn.execute(select(sales.payment.c.number).join(
            m.party, m.party.c.id == sales.payment.c.customer_id).where(m.party.c.name == CUSTOMER)
            .order_by(sales.payment.c.number).limit(1)).scalar_one()
    # the longest card can also be undone, with a reason
    run(engine, "reverse_payment", {"payment": first, "reason": "not received"})
    assert customer_state(engine)["owes"] == D(ref["amount"])


def test_a_refund_of_very_many_credits_is_offered_the_way_on(engine):
    run(engine, "add_customer", {"name": CUSTOMER})
    credits = amounts_of(105)
    for amount in credits:
        run(engine, "record_payment", {"customer": CUSTOMER, "amount": str(amount), "account": "1100",
                                       "date": LATE})
    total = sum(credits)
    before = customer_state(engine)
    args = {"customer": CUSTOMER, "amount": str(total), "account": "1100", "date": PAY_DAY}
    with pytest.raises(Refusal) as caught:
        propose(engine, "refund_customer", args)
    assert caught.value.code == "refund_credits_limit", caught.value.message
    assert "105 payments" in caught.value.message and "Nothing was saved." in caught.value.message
    assert customer_state(engine) == before
    cards = follow_customer(engine, "refund_customer", "refund_credits_limit", args)
    end = customer_state(engine)
    assert len(cards) > 1 and end["credit"] == 0 and end["owes"] == 0
    assert end["bank"] == before["bank"] - total


def test_very_many_earlier_payments_alike_are_one_warning_and_the_invoices_are_not_blamed(engine, monkeypatch):
    run(engine, "add_customer", {"name": CUSTOMER})
    for amount in amounts_of(51):
        run(engine, "record_payment", {"customer": CUSTOMER, "amount": str(amount), "account": "1100",
                                       "date": LATE, "reference": "CARD"})
    for _ in range(2):
        run(engine, "create_invoice", {"customer": CUSTOMER,
                                       "items": [{"item": "Copper Wire", "quantity": "1", "rate": "50.00"}]})
    args = {"customer": CUSTOMER, "amount": "100.00", "oldest_first": True, "account": "1100", "reference": "CARD"}
    card = propose(engine, "record_payment", args)
    assert card.status == "card", card.text
    [warning] = [w for w in card.card["warnings"] if "second payment" in w]
    assert f"{CUSTOMER} already has 51 payments like this one" in warning
    assert len([label for label, _ in card.card["lines"] if label == "Applied to"]) == 2

    # when not even one invoice would have room, the card is left to its own limits
    monkeypatch.setattr(sales_service, "ONE_CARD_SPARE_LINES", 100)
    again = propose(engine, "record_payment", args)
    assert again.status == "card", again.text
    approve(engine, again)
    assert {status for status, _ in customer_state(engine)["invoices"].values()} == {"paid"}


def small_card(monkeypatch, bills: int):
    """One card that takes `bills` lines of bills, so the way on can be walked with a few bills."""
    monkeypatch.setattr(sp, "ALWAYS_FITS", 0)
    monkeypatch.setattr(sp, "CARD_SPARE_LINES", 93 - bills)  # seven lines of a payment card are not bills


def follow_named(engine, amount: Decimal, names: list[str], supplier=SUPPLIER) -> list:
    """Pay the named bills the way each refusal offers, naming what is left, until the amount is paid."""
    left, names, cards = amount, list(names), []
    while left:
        args = {"supplier": supplier, "amount": str(left), "bills": names, "pay_from": "1100", "date": PAY_DAY}
        try:
            card = propose(engine, "pay_supplier", args)
            step, taken = left, names
        except Refusal as refusal:
            assert refusal.code == "payment_bills_limit", refusal.message
            ref = refusal.data["choices"][0]["ref"]
            step, taken = D(ref["amount"]), ref["bills"]
            assert 0 < step < left and set(taken) < set(names)
            card = propose(engine, "pay_supplier", {**args, "amount": str(step), "bills": taken})
        assert card.status == "card", card.text
        approve(engine, card)
        cards.append(card)
        left -= step
        names = [name for name in names if name not in taken]
    return cards


def taxed_bills(engine, count: int, days=()) -> list[str]:
    """`count` bills of 100.00 and 10.00 tax, each taking over its delivery, so each is two open items. `days` dates
    each bill."""
    owner = door.person(engine)
    with engine.connect() as conn:
        company_id = conn.execute(select(m.company.c.id)).scalar_one()
    takeover._setup(engine, company_id)
    takeover._add_tax(engine, owner)
    deliveries = [run(engine, "record_goods_received", {
        "supplier": takeover.SUPPLIER, "date": EARLY, "settlement": "still_owed",
        "lines": [{"item": takeover.ITEM, "quantity": "10", "rate": "10.00"}]}).data["number"] for _ in range(count)]
    return [run(engine, "record_bill", {
        "supplier": takeover.SUPPLIER, "date": day, "goods_received": delivery,
        "lines": [{"account": "6300", "amount": "100.00", "taxes": ["INPUT10"]}]}).data["number"]
        for delivery, day in zip(deliveries, days or [LATE] * count)]


def test_the_named_range_ends_at_the_last_bill_when_tax_is_dated_in_another_order(engine, monkeypatch):
    names = taxed_bills(engine, 4, ["2026-10-23", "2026-10-22", "2026-10-21", "2026-10-20"])
    small_card(monkeypatch, 6)
    refusal = refused(engine, {"supplier": takeover.SUPPLIER, "amount": "440.00", "bills": names, "pay_from": "1100",
                               "date": PAY_DAY})
    assert refusal.code == "payment_bills_limit", refusal.message
    assert refusal.data["choices"][0]["ref"] == {"amount": "330.00", "bills": names[:3]}
    assert f"Name the oldest 3 first ({names[0]} to {names[2]}) and pay 330.00." in refusal.message


def test_sixty_taxed_bills_named_past_one_card_keep_each_bill_whole_and_end_paid(engine):
    names = taxed_bills(engine, 60)
    supplier = takeover.SUPPLIER
    before = state(engine, supplier=supplier)
    assert before["owed"] == D("6600.00")
    args = {"supplier": supplier, "amount": "6600.00", "bills": names, "pay_from": "1100", "date": PAY_DAY}
    refusal = refused(engine, args)
    assert refusal.code == "payment_bills_limit", refusal.message
    # ninety lines fit a card: two for each of forty-five bills
    assert refusal.data["choices"][0]["ref"] == {"amount": "4950.00", "bills": names[:45]}
    for text in ("would settle 60 bills", "at most 45 of them", "Name the oldest 45 first", "pay 4,950.00",
                 "1,650.00", names[0], names[44], "Nothing was saved."):
        assert text in refusal.message

    cards = follow_named(engine, D("6600.00"), names, supplier)
    assert [len(applied(card)) for card in cards] == [90, 30]
    assert line(cards[0], "Total still owed") == "1,650.00"
    end = state(engine, supplier=supplier)
    assert end["owed"] == 0 and end["bank"] == before["bank"] - D("6600.00") and end["payments"] == 2
    with engine.connect() as conn:
        rows = conn.execute(select(supplier_payable.c.status, supplier_payable.c.outstanding)).all()
    assert len(rows) == 120 and {tuple(row) for row in rows} == {("paid", D("0.00"))}


def test_part_of_one_named_taxed_bill_is_paid(engine):
    [number] = taxed_bills(engine, 1)
    supplier = takeover.SUPPLIER
    args = {"supplier": supplier, "amount": "60.00", "bills": [number], "pay_from": "1100", "date": PAY_DAY}
    card = propose(engine, "pay_supplier", args)
    assert card.status == "card", card.text
    assert applied(card) == [(number, "60.00 of 100.00 owed; 40.00 remains")]
    assert line(card, "Total still owed") == "50.00"
    approve(engine, card)
    card = propose(engine, "pay_supplier", {**args, "amount": "50.00"})
    assert card.status == "card", card.text
    assert [value for label, value in card.card["lines"] if label == f"Applied to {number}"] == [
        "40.00 of 40.00 owed; 0.00 remains", "10.00 of 10.00 owed; 0.00 remains"]
    approve(engine, card)
    assert state(engine, supplier=supplier)["owed"] == 0


def test_a_starting_bill_is_named_by_its_old_number_past_one_card_and_on_hold(engine, monkeypatch):
    run(engine, "add_supplier", {"name": SUPPLIER})
    run(engine, "record_opening_position", {"supplier_lines": [
        {"supplier": SUPPLIER, "amount": "50.00", "old_reference": "INV-2"}]})
    bills = [run(engine, "record_bill", {"supplier": SUPPLIER, "date": LATE,
                                         "lines": [{"account": "6300", "amount": amount}]}).data["number"]
             for amount in ("50.00", "30.00")]
    opening = "OP-2025-00001 (old number INV-2)"
    before = state(engine)
    assert before["owed"] == D("130.00")
    card = propose(engine, "pay_supplier", pay("50.00", bills=["inv-2"]))
    assert card.status == "card", card.text
    assert applied(card) == [(opening, "50.00 of 50.00 owed; 0.00 remains")]

    small_card(monkeypatch, 1)
    names = ["INV-2", *bills]
    refusal = refused(engine, pay("130.00", bills=names))
    assert refusal.code == "payment_bills_limit", refusal.message
    assert refusal.data["choices"][0]["ref"] == {"amount": "50.00", "bills": ["INV-2"]}
    assert opening in refusal.message

    with engine.begin() as conn:
        conn.execute(supplier_payable.update().where(supplier_payable.c.old_reference == "INV-2").values(on_hold=True))
    held = refused(engine, pay("50.00", bills=["INV-2"]))
    assert held.code == "bills_on_hold" and f"{opening}: on hold." in held.message
    skipped = propose(engine, "pay_supplier", pay("50.00"))
    assert skipped.status == "card", skipped.text
    assert line(skipped, f"Skipped {opening}") == "50.00"
    with engine.begin() as conn:
        conn.execute(supplier_payable.update().where(supplier_payable.c.old_reference == "INV-2").values(on_hold=False))

    cards = follow_named(engine, D("130.00"), names)
    assert [[label for label, _ in applied(card)] for card in cards] == [[opening], [bills[0]], [bills[1]]]
    end = state(engine)
    assert end["owed"] == 0 and end["bank"] == before["bank"] - D("130.00")


def four_bills(engine) -> list[str]:
    run(engine, "add_supplier", {"name": SUPPLIER})
    return [run(engine, "record_bill", {"supplier": SUPPLIER, "date": day,
                                        "lines": [{"account": "6300", "amount": "100.00"}]}).data["number"]
            for day in ("2026-10-02", "2026-10-03", "2026-10-04", "2026-10-05")]


@pytest.mark.parametrize("above_the_count", [False, True])
def test_two_payments_at_once_of_the_same_named_bills_pay_once(engine, monkeypatch, above_the_count):
    if above_the_count:
        monkeypatch.setattr(sp, "MAX_ITEMS", 2)
    names = four_bills(engine)
    for args in (pay("150.00", bills=names[:2]), pay("150.00")):
        before = state(engine)
        first = propose(engine, "pay_supplier", args)
        second = propose(engine, "pay_supplier", args)
        assert first.status == second.status == "card"
        approve(engine, first)
        out = approvals.approve(engine, second.approval_id, second.digest)
        assert out.status != "committed", out.text
        end = state(engine)
        assert end["owed"] == before["owed"] - D("150.00") and end["payments"] == before["payments"] + 1
    assert state(engine)["owed"] == D("100.00")


def test_a_back_dated_bill_between_two_steps_is_paid_first_and_shown(engine, monkeypatch):
    names = four_bills(engine)
    small_card(monkeypatch, 2)
    before = state(engine)
    refusal = refused(engine, pay("400.00"))
    assert refusal.data["choices"][0]["ref"] == {"amount": "200.00"}
    run(engine, "pay_supplier", pay("200.00"))
    late = run(engine, "record_bill", {"supplier": SUPPLIER, "date": "2026-10-01",
                                       "lines": [{"account": "6300", "amount": "70.00"}]}).data["number"]
    # the rest of the first amount now goes to the bill that came in between, and the card says so
    card = propose(engine, "pay_supplier", pay("170.00"))
    assert card.status == "card", card.text
    assert applied(card) == [(late, "70.00 of 70.00 owed; 0.00 remains"),
                             (names[2], "100.00 of 100.00 owed; 0.00 remains")]
    assert line(card, "Total still owed") == "100.00"
    approve(engine, card)
    run(engine, "pay_supplier", pay("100.00"))
    end = state(engine)
    assert end["owed"] == 0 and end["bank"] == before["bank"] - D("470.00")
    assert set(end["items"].values()) == {("paid", D("0.00"))}


def test_a_bill_recorded_between_two_named_steps_is_left_alone(engine, monkeypatch):
    names = four_bills(engine)
    small_card(monkeypatch, 2)
    run(engine, "pay_supplier", pay("200.00", bills=names[:2]))
    late = run(engine, "record_bill", {"supplier": SUPPLIER, "date": "2026-10-01",
                                       "lines": [{"account": "6300", "amount": "70.00"}]}).data["number"]
    card = propose(engine, "pay_supplier", pay("200.00", bills=names[2:]))
    assert [n for n, _ in applied(card)] == names[2:]
    assert line(card, "Total still owed") == "70.00"
    approve(engine, card)
    assert state(engine)["items"][late] == ("open", D("70.00"))


def test_a_bill_with_too_long_a_history_is_named_with_the_reason(engine, monkeypatch):
    names = four_bills(engine)
    for _ in range(4):
        run(engine, "pay_supplier", pay("1.00", bills=[names[2]]))
    monkeypatch.setattr(sp, "MAX_HISTORY_PER_ITEM", 3)
    why = f"{names[2]} cannot be paid this way: it has more than 3 payments stored against it."

    every = refused(engine, pay("396.00"))
    assert every.code == "payment_items_limit" and why in every.message and "Name the other bills" in every.message

    refusal = refused(engine, pay("396.00", bills=names))
    assert refusal.code == "payment_bills_limit", refusal.message
    assert why in refusal.message and "Leave it out" in refusal.message
    assert "card can show" not in refusal.message
    assert refusal.data["choices"][0]["ref"] == {"amount": "200.00", "bills": names[:2]}
    run(engine, "pay_supplier", pay("200.00", bills=names[:2]))

    stuck = refused(engine, pay("196.00", bills=names[2:]))
    assert stuck.code == "payment_items_limit" and why in stuck.message
    run(engine, "pay_supplier", pay("100.00", bills=[names[3]]))  # a bill after it is paid by naming it
    assert state(engine)["owed"] == D("96.00")


def test_too_long_a_history_of_many_bills_together_is_said_as_it_is(engine, monkeypatch):
    names = four_bills(engine)
    for name in names[:3]:
        run(engine, "pay_supplier", pay("1.00", bills=[name]))
    monkeypatch.setattr(sp, "MAX_HISTORY", 2)
    refusal = refused(engine, pay("397.00", bills=names))
    assert refusal.code == "payment_bills_limit", refusal.message
    assert "one payment can check the stored history of at most 2 of them" in refusal.message
    assert "card can show" not in refusal.message
    assert refusal.data["choices"][0]["ref"] == {"amount": "198.00", "bills": names[:2]}
    every = refused(engine, pay("397.00"))
    assert every.code == "payment_items_limit" and "Name the bills to pay." in every.message
    run(engine, "pay_supplier", pay("198.00", bills=names[:2]))
    run(engine, "pay_supplier", pay("199.00", bills=names[2:]))
    assert state(engine)["owed"] == 0


def test_very_many_held_bills_are_refused_with_a_count_and_a_sum(engine, monkeypatch):
    names = four_bills(engine)
    monkeypatch.setattr(sp, "SKIPPED_LISTED", 2)
    for name in names[:3]:
        run(engine, "hold_bill", {"bill": name})
    above = refused(engine, pay("101.00"))
    assert above.code == "payment_above_unheld"
    assert above.message.endswith("3 bills, 300.00 in all, are on hold."), above.message
    named = refused(engine, pay("300.00", bills=names[:3]))
    assert named.message == "3 of the named bills are on hold, 300.00 in all. Release them first."
    run(engine, "hold_bill", {"bill": names[3]})
    every = refused(engine, pay("1.00"))
    assert every.code == "bills_on_hold"
    assert every.message == f"Every open bill of {SUPPLIER} is on hold: 4 bills, 400.00 in all. Release one first."


def test_stored_books_are_checked_for_an_item_the_payment_does_not_settle(engine, monkeypatch):
    names = four_bills(engine)
    with engine.begin() as conn:
        conn.execute(supplier_payable.update().where(supplier_payable.c.source_number == names[3]).values(
            outstanding=D("40.00"), functional_outstanding=D("40.00")))
    for above_the_count in (False, True):
        if above_the_count:
            monkeypatch.setattr(sp, "MAX_ITEMS", 2)
        assert refused(engine, pay("100.00")).code == "payment_source"
        assert refused(engine, pay("100.00", bills=[names[0]])).code == "payment_source"


def planned(engine, amount: str, number: str) -> tuple[int, Decimal]:
    """The statements that planning one named payment sends, and the total the plan says is still owed."""
    seen = []

    def note(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    with engine.connect() as conn:
        ctx = company_ctx(conn)
        supplier_id, bank_id = (conn.execute(select(table.c.id).where(column == value)).scalar_one()
                                for table, column, value in ((m.party, m.party.c.name, SUPPLIER),
                                                             (m.account, m.account.c.number, "1100")))
        request = sp.PaySupplier(supplier_id, bank_id, amount, dt.date.fromisoformat(PAY_DAY), bills=(number,))
        event.listen(engine, "before_cursor_execute", note)
        try:
            plan = sp.plan_payment(ctx, request)
        finally:
            event.remove(engine, "before_cursor_execute", note)
    return len(seen), plan.owed_after


def test_more_open_bills_with_payments_and_credits_cost_no_more_statements(engine):
    names = four_bills(engine)

    def history(name):
        run(engine, "pay_supplier", pay("5.00", bills=[name]))
        out = run(engine, "pay_supplier", pay("6.00", bills=[name]))
        run(engine, "reverse_supplier_payment", {"payment": out.data["number"], "reason": "not sent"})

    history(names[1])
    few, owed = planned(engine, "10.00", names[0])
    assert owed == D("385.00")
    for name in names[2:]:
        history(name)
    for _ in range(3):
        run(engine, "record_bill", {"supplier": SUPPLIER, "date": LATE,
                                    "lines": [{"account": "6300", "amount": "30.00"}]})
    many, owed = planned(engine, "10.00", names[0])
    assert many == few
    assert owed == D("465.00")  # 490.00 of bills, less 5.00 paid on each of three, less the 10.00 paid now
