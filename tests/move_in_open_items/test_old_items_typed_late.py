"""A forgotten old invoice or bill typed after the files: the two guards against entering one twice."""
from __future__ import annotations

from decimal import Decimal

import pytest
from open_items_helpers import (BILL_MAP, BILLS, BILLS_CSV, INVOICE_MAP, INVOICES, INVOICES_CSV, hold_csv,
                                prepare, propose, refuse, run)
from sqlalchemy import select, update

from erpclaw_core.payable_tables import supplier_payable
from erpclaw_core.receivable_tables import customer_opening_receivable

OPENING = "record_opening_position"


@pytest.fixture
def after_files(engine):
    prepare(engine)
    hold_csv(engine, "owner", "inv.csv", INVOICES_CSV.encode())
    run(engine, INVOICES, {"file": "inv.csv", "source": "spreadsheet", "column_map": dict(INVOICE_MAP)})
    hold_csv(engine, "owner", "bills.csv", BILLS_CSV.encode())
    run(engine, BILLS, {"file": "bills.csv", "source": "spreadsheet", "column_map": dict(BILL_MAP)})
    return engine


def _invoice_number(engine, old: str) -> str:
    from erpclaw_sales import tables

    with engine.connect() as conn:
        return conn.execute(select(tables.invoice.c.number).where(tables.invoice.c.old_number == old)).scalar_one()


def _warnings(card) -> list[str]:
    return list(card.card["warnings"])


def test_a_typed_line_with_the_old_reference_of_a_file_invoice_is_refused(after_files):
    number = _invoice_number(after_files, "QB-102")
    caught = refuse(after_files, OPENING, {"customer_lines": [
        {"customer": "Hooli", "amount": "450.00", "old_reference": " qb-102 "}]})
    assert caught.code == "old_item_already_open"
    assert number in caught.message and "QB-102" in caught.message and "450.00" in caught.message


def test_a_typed_line_with_the_old_reference_of_a_file_bill_is_refused(after_files):
    caught = refuse(after_files, OPENING, {"supplier_lines": [
        {"supplier": "Initech Supply", "amount": "10.00", "old_reference": "B-771"}]})
    assert caught.code == "old_item_already_open"
    assert "B-771" in caught.message and "860.00" in caught.message


def test_the_same_old_reference_of_another_party_goes_in(after_files):
    card = propose(after_files, OPENING, {"customer_lines": [
        {"customer": "Acme Corporation", "amount": "450.00", "old_reference": "QB-102"}]})
    assert card.status == "card"
    assert _warnings(card) == ["You or your accountant can split this into capital and retained earnings later."]


def test_a_second_typed_line_with_the_same_old_reference_is_refused(after_files):
    args = {"customer_lines": [{"customer": "Hooli", "amount": "300.00", "old_reference": "OLD-7"}]}
    run(after_files, OPENING, args)
    caught = refuse(after_files, OPENING, args)
    assert caught.code == "old_item_already_open"
    assert "OP-" in caught.message and "OLD-7" in caught.message and "300.00" in caught.message


def test_a_paid_typed_item_does_not_stop_its_reference(after_files):
    args = {"customer_lines": [{"customer": "Hooli", "amount": "300.00", "old_reference": "OLD-7"}]}
    run(after_files, OPENING, args)
    with after_files.begin() as conn:
        conn.execute(update(customer_opening_receivable).values(outstanding=Decimal("0.00"), status="paid"))
    assert propose(after_files, OPENING, args).status == "card"


def test_the_refusal_comes_again_at_approval_when_the_item_came_in_meanwhile(after_files):
    args = {"customer_lines": [{"customer": "Hooli", "amount": "300.00", "old_reference": "OLD-7"}]}
    first = propose(after_files, OPENING, args)
    run(after_files, OPENING, {"customer_lines": [{"customer": "Hooli", "amount": "300.00", "old_reference": "old-7"}]})
    from erpclaw_core import approvals

    out = approvals.approve(after_files, first.approval_id, first.digest)
    assert out.status != "committed" and out.data["code"] == "old_item_already_open", (out.status, out.text)
    with after_files.connect() as conn:
        assert len(conn.execute(select(customer_opening_receivable.c.id)).all()) == 1


def test_a_line_without_a_reference_for_the_amount_of_a_file_invoice_warns_and_goes_in(after_files):
    number = _invoice_number(after_files, "QB-102")
    args = {"customer_lines": [{"customer": "Hooli", "amount": "450.00"}]}
    card = propose(after_files, OPENING, args)
    assert card.status == "card"
    warn = next(w for w in _warnings(card) if number in w)
    assert "Hooli" in warn and "450.00" in warn and "QB-102" in warn
    assert any(a.get("where") == "warnings" and a.get("value") == "450.00" for a in card.card["amounts"])
    run(after_files, OPENING, args)
    with after_files.connect() as conn:
        assert conn.execute(select(customer_opening_receivable.c.amount)).scalars().all() == [Decimal("450.00")]


def test_a_line_without_a_reference_for_the_amount_of_a_typed_bill_warns_and_goes_in(after_files):
    args = {"supplier_lines": [{"supplier": "Pied Piper Parts", "amount": "220.75"}]}
    card = propose(after_files, OPENING, args)
    warn = next(w for w in _warnings(card) if "Pied Piper Parts" in w)
    assert "220.75" in warn and "B-772" in warn
    run(after_files, OPENING, args)
    again = propose(after_files, OPENING, args)
    assert any("OP-" in w for w in _warnings(again))
    with after_files.connect() as conn:
        assert Decimal("220.75") in conn.execute(select(supplier_payable.c.amount)).scalars().all()


def test_a_line_of_another_amount_or_another_party_has_no_warning(after_files):
    for line in ({"customer": "Hooli", "amount": "451.00"}, {"customer": "Acme Corporation", "amount": "450.00"}):
        card = propose(after_files, OPENING, {"customer_lines": [line]})
        assert _warnings(card) == ["You or your accountant can split this into capital and retained earnings later."]


def test_a_card_with_a_bank_line_is_refused_once_a_position_stands(after_files):
    run(after_files, OPENING, {"bank_lines": [{"account": "1100", "amount": "100.00"}]})
    caught = refuse(after_files, OPENING, {"bank_lines": [{"account": "1100", "amount": "50.00"}]})
    assert caught.code == "opening_already_exists"
    caught = refuse(after_files, OPENING, {"bank_lines": [{"account": "1100", "amount": "50.00"}],
                                           "customer_lines": [{"customer": "Hooli", "amount": "9.00"}]})
    assert caught.code == "opening_already_exists"
    run(after_files, OPENING, {"customer_lines": [{"customer": "Hooli", "amount": "9.00"}]})


def test_a_part_paid_item_warns_with_what_is_still_open(after_files):
    run(after_files, OPENING, {"customer_lines": [{"customer": "Hooli", "amount": "450.00", "old_reference": "R1"}]})
    with after_files.begin() as conn:
        conn.execute(update(customer_opening_receivable).values(outstanding=Decimal("200.00"), status="open"))
    card = propose(after_files, OPENING, {"customer_lines": [{"customer": "Hooli", "amount": "450.00"}]})
    warn = next(w for w in _warnings(card) if "R1" in w)
    assert "450.00" in warn and "200.00 USD still open" in warn and "open for 450.00" not in warn
    shown = {a["value"] for a in card.card["amounts"] if a.get("where") == "warnings"}
    assert {"450.00", "200.00"} <= shown


def test_a_part_paid_file_invoice_warns_with_what_is_still_open(after_files):
    number = _invoice_number(after_files, "QB-102")
    run(after_files, "record_payment", {"customer": "Hooli", "amount": "350.00", "invoice": number})
    card = propose(after_files, OPENING, {"customer_lines": [{"customer": "Hooli", "amount": "450.00"}]})
    warn = next(w for w in _warnings(card) if number in w)
    assert "450.00" in warn and "100.00 USD still open" in warn
    assert "100.00" in {a["value"] for a in card.card["amounts"] if a.get("where") == "warnings"}


def test_a_later_card_calls_its_equity_a_change_and_does_not_say_the_business_owes_more(after_files):
    run(after_files, OPENING, {"customer_lines": [{"customer": "Hooli", "amount": "50.00"}]})
    card = propose(after_files, OPENING, {"supplier_lines": [{"supplier": "Initech Supply", "amount": "50.00"}]})
    line = next(text for label, text in card.card["lines"] if label.startswith("Opening balance"))
    assert line.startswith("change to the opening equity")
    assert not any("owes more" in w for w in _warnings(card))


def test_a_payment_names_the_card_of_each_old_item_it_settles(after_files):
    run(after_files, OPENING, {"customer_lines": [{"customer": "Acme Corporation", "amount": "100.00"}]})
    run(after_files, OPENING, {"customer_lines": [{"customer": "Acme Corporation", "amount": "70.00"}]})
    card = propose(after_files, "record_payment", {"customer": "Acme Corporation", "amount": "5000.00", "oldest_first": True})
    applied = [text for label, text in card.card["lines"] if label == "Applied to" and "opening balance" in text]
    assert len(applied) == 2 and len({text.split(" (")[0] for text in applied}) == 2, applied
    assert all("OP-" in text for text in applied), applied
