"""Undo a journal in another currency, then act on its document again, through the door on the demo books.

The story: Stark Manufacturing (books in USD) records a bill of 800.00 EUR from a Berlin supplier on 6200
Electricity at the stored rate 1.085, so 868.00 USD in the books. The owner moves the line to 6100 Rent by
mistake (a journal in EUR, 800.00 EUR = 868.00 USD), then undoes that journal. The undo card names each line in
its own money and in the books' money, "800.00 EUR (868.00 USD)", and its figures are the books' 868.00 USD,
never the 800.00 shown as dollars. The undo posts the exact mirror (euros, rate and books amounts). Then the owner
acts on the bill again: a second undo of the same journal is refused, 6100's lines read back in both monies, and
the bill is paid (or, in the other case, cancelled) with the figures of the bill alone.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_purchases import tables as t

SUPPLIER = "Berlin Supplier"
BILL_DAY = "2026-10-20"
TODAY = "2026-10-26"  # the suite's pinned day
OCTOBER = {"kind": "from_to", "start": "2026-10-01", "end": "2026-10-31"}


@pytest.fixture
def books(engine, monkeypatch, tmp_path):
    """The demo books, a supplier in Berlin, and the euro's rate on the bill's day; no outside rate lookup."""
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    owner = door.person(engine)
    _play(engine, owner, "add_supplier", {"name": SUPPLIER})
    _play(engine, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.085", "date": BILL_DAY})
    return engine, owner


def _play(eng, owner, name, fields):
    card = door.act(eng, name, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _balances(eng, *numbers):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return {n: ledger.balance(ctx, ledger.account_by_number(ctx, n)["id"], date(2026, 10, 31))
                for n in numbers}


def _reversal_lines(eng, number):
    le, p, a = m.ledger_entry, m.posting, m.account
    with eng.connect() as conn:
        rows = conn.execute(select(p.c.posting_date, a.c.number, le.c.debit, le.c.credit, le.c.currency,
                                   le.c.rate, le.c.functional_debit, le.c.functional_credit).join(
            le, le.c.posting_id == p.c.id).join(a, a.c.id == le.c.account_id).where(
            p.c.voucher_type == "journal:reversal", p.c.voucher_id == number).order_by(le.c.line_no)).all()
    return [tuple(r) for r in rows]


def _owed(eng, bill):
    with eng.connect() as conn:
        item = conn.execute(select(supplier_payable).where(
            supplier_payable.c.source_type == "supplier_bill",
            supplier_payable.c.source_number == bill)).mappings().one()
        status = conn.execute(select(t.purchase_bill.c.status).where(
            t.purchase_bill.c.number == bill)).scalar_one()
    return item["outstanding"], item["functional_outstanding"], item["status"], status


@pytest.mark.parametrize("then", ["pay", "cancel"])
def test_a_foreign_journal_undone_shows_both_monies_then_the_bill_is_paid_or_cancelled(books, then):
    eng, owner = books
    _, billed = _play(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "800.00"}],
        "date": BILL_DAY, "currency": "EUR"})
    bill = billed["data"]["number"]
    moved_card, moved = _play(eng, owner, "recategorize_transaction",
                              {"voucher": bill, "line": 1, "account": "6100"})
    assert {r["label"]: r["value"] for r in moved_card["rows"]}["Line"] == (
        "800.00 EUR = 868.00 USD debit on 6200 Electricity")
    journal = moved["data"]["number"]
    assert _balances(eng, "6100", "6200") == {"6100": Decimal("868.00"), "6200": Decimal("0.00")}

    # The undo card: each line in its own money and in the books' money; the figures are the books' figures.
    card = door.act(eng, "reverse_journal", {"journal": journal}, owner)
    assert card["kind"] == "card", card
    assert card["currency"] == "USD"
    rows = {r["label"]: r for r in card["rows"]}
    assert rows["Journal"]["value"] == journal
    assert rows["Dated"]["value"] == "20 Oct 2026"
    assert rows["Reversal date"]["value"] == "26 Oct 2026"
    assert (rows["Amount"]["value"], rows["Amount"]["amounts"]) == ("800.00 EUR (868.00 USD)", ["868.00"])
    assert [(b["text"], b["amount"]) for b in card["books"]][:2] == [
        ("6200 Electricity: debit 800.00 EUR (868.00 USD)", "868.00"),
        ("6100 Rent: credit 800.00 EUR (868.00 USD)", "868.00")]
    assert not any("800.00 USD" in r["value"] for r in card["rows"]), card["rows"]
    assert not any("800.00 USD" in b["text"] for b in card["books"]), card["books"]

    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == (f"Undid journal {journal}: 800.00 EUR (868.00 USD), reversed on 26 Oct 2026; "
                              "the original entries are kept.")
    assert [(a["what"], a["value"], a["currency"]) for a in posted["amounts"]] == [("amount", "868.00", "USD")]
    assert posted["data"] == {"number": journal, "amount": "868.00",
                              "transaction_currency": "EUR", "transaction_amount": "800.00"}
    # The posting stays as it was: the exact mirror in euros, at the move's rate, with the books' amounts.
    when, rate = date(2026, 10, 26), Decimal("1.085")
    assert _reversal_lines(eng, journal) == [
        (when, "6200", Decimal("800.00"), Decimal("0.00"), "EUR", rate, Decimal("868.00"), Decimal("0.00")),
        (when, "6100", Decimal("0.00"), Decimal("800.00"), "EUR", rate, Decimal("0.00"), Decimal("868.00"))]
    assert _balances(eng, "6100", "6200") == {"6100": Decimal("0.00"), "6200": Decimal("868.00")}

    # Act again: the same undo is refused; the account's lines read the move and its undo in both monies.
    again = door.act(eng, "reverse_journal", {"journal": journal}, owner)
    assert (again["kind"], again["code"]) == ("refusal", "already_reversed"), again
    read = door.act(eng, "list_transactions", {"account": "6100", "period": OCTOBER}, owner)
    assert read["kind"] == "read", read
    assert [(r["debit"], r["credit"], r["balance"], r["transaction_currency"], r["transaction_debit"],
             r["transaction_credit"]) for r in read["data"]["rows"]] == [
        ("868.00", "0.00", "868.00", "EUR", "800.00", "0.00"),
        ("0.00", "868.00", "0.00", "EUR", "0.00", "800.00")]
    assert read["data"]["closing"] == "0.00"

    if then == "pay":
        _, paid = _play(eng, owner, "pay_supplier", {
            "supplier": SUPPLIER, "amount": "800.00", "currency": "EUR", "rate": "1.085", "date": TODAY})
        assert "868.00 USD" in paid["text"], paid["text"]
        assert _owed(eng, bill) == (Decimal("0.00"), Decimal("0.00"), "paid", "submitted")
        assert _balances(eng, "6100", "6200", "2100") == {
            "6100": Decimal("0.00"), "6200": Decimal("868.00"), "2100": Decimal("0.00")}
    else:
        cancel = door.act(eng, "cancel_bill", {"bill": bill}, owner)
        assert cancel["kind"] == "card", cancel
        # The bill's own figures, off the account the line stands on again, and nothing on 6100.
        assert {r["label"]: r["value"] for r in cancel["rows"]}["Total"] == "800.00 EUR = 868.00 USD"
        assert cancel["books"][0]["text"] == "Electricity (6200 Electricity) -800.00 EUR = 868.00 USD"
        assert not any("6100" in b["text"] for b in cancel["books"]), cancel["books"]
        done = door.approve(eng, cancel["card_id"], cancel["digest"], owner)
        assert done["kind"] == "posted", done
        assert _owed(eng, bill)[1:] == (Decimal("0.00"), "reversed", "cancelled")
        assert _balances(eng, "6100", "6200", "2100") == {
            "6100": Decimal("0.00"), "6200": Decimal("0.00"), "2100": Decimal("0.00")}
