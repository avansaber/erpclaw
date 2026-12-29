"""Keep books in euros, pounds, or any supported currency. Through the door on made-up books."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.money import MINOR_UNITS, MoneyError, to_amount

from conftest import drop_everything, empty_books


def _new_pending():
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    return eng, door.person(eng)


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def _seeded_codes(eng):
    with eng.connect() as conn:
        return sorted(conn.execute(select(m.currency.c.code)).scalars())


def test_setup_eur_card_books_and_invoice_at_scale_two():
    eng, owner = _new_pending()
    try:
        card = door.act(eng, "set_up_company", {"name": "Euro Co", "currency": "EUR"}, owner)
        assert card["kind"] == "card", card
        assert _rows(card)["Currency"] == "Euro (EUR). This can't be changed after your first posting."
        assert card["currency"] == "EUR"
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        books = door.books(eng)
        assert books["currency"] == "EUR"
        assert books["company"] == "Euro Co"
        assert books["set_up"] is True
        _play(eng, owner, "add_customer", {"name": "Acme Corporation"})
        _play(eng, owner, "add_item",
              {"name": "Copper Wire", "price": "800.00", "unit": "each", "kind": "service"})
        card, posted = _play(eng, owner, "create_invoice",
                             {"customer": "Acme Corporation",
                              "items": [{"item": "Copper Wire", "quantity": "1", "rate": "800.00"}]})
        assert posted["data"]["total"] == "800.00"
        lines = [line for posting in posted["ledger"] for line in posting["lines"]]
        assert sorted(line["amount"] for line in lines) == ["800.00", "800.00"]
    finally:
        drop_everything(eng)
        eng.dispose()


def test_setup_jpy_books_and_scale_zero():
    eng, owner = _new_pending()
    try:
        card = door.act(eng, "set_up_company", {"name": "Yen Co", "currency": "JPY"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        assert door.books(eng)["currency"] == "JPY"
        assert to_amount("800", "JPY") == Decimal("800")
        # JPY allows 0 places: non-zero extra places are refused. ("800.00" normalizes
        # to "800" in to_amount, which strips trailing zeros; the database strictly
        # refuses any decimal point for JPY.)
        with pytest.raises(MoneyError):
            to_amount("800.01", "JPY")
        with eng.connect() as conn:
            ctx = company_ctx(conn)
            bank = ledger.account_by_number(ctx, "1100")["id"]
            first = ledger.post(ctx, ctx.today, "journal", new_id(),
                                [ledger.Line(bank, debit=Decimal("800")),
                                 ledger.Line(ledger.account_by_number(ctx, "4100")["id"],
                                             credit=Decimal("800"))])
            conn.commit()
            # A raw "800.00" spelling for JPY is refused at the database level.
            from sqlalchemy import text as _text
            with pytest.raises(IntegrityError, match="ck_entry_debit_scale|ck_entry_functional_v31"):
                with conn.begin_nested():
                    conn.execute(_text(
                        "INSERT INTO ledger_entry (id, company_id, posting_id, line_no, account_id, "
                        "party_id, debit, credit, currency, rate, functional_currency, "
                        "functional_debit, functional_credit, kind, dimension_set_id) "
                        "VALUES (:i, :c, :p, 92, :a, NULL, '800.00', '0', 'JPY', '1', 'JPY', "
                        "'800', '0', 'measured', NULL)"),
                        {"i": new_id(), "c": ctx.company_id, "p": first.posting_id, "a": bank})
            conn.rollback()
    finally:
        drop_everything(eng)
        eng.dispose()


def test_setup_unknown_currency_is_refused_with_full_sorted_choices():
    eng, owner = _new_pending()
    try:
        out = door.act(eng, "set_up_company", {"name": "Unknown Co", "currency": "xx"}, owner)
        assert out["kind"] == "refusal", out
        assert out["code"] == "currency_not_supported"
        assert out["text"] == "ERPClaw cannot keep books in XX."
        expected = _seeded_codes(eng)
        assert [c["label"] for c in out["choices"]] == expected
        assert out["choices"] == sorted(out["choices"], key=lambda c: c["label"])
        for code in ("CAD", "CHF", "EUR", "GBP", "JPY", "USD"):
            assert code in expected
        assert len(expected) > 100
    finally:
        drop_everything(eng)
        eng.dispose()


def test_setup_missing_currency_lists_every_code():
    eng, owner = _new_pending()
    try:
        out = door.act(eng, "set_up_company", {"name": "No Currency Co"}, owner)
        assert out["kind"] == "refusal", out
        assert out["code"] == "setup_currency_missing"
        expected = _seeded_codes(eng)
        assert [c["label"] for c in out["choices"]] == expected
        assert len(expected) > 100
    finally:
        drop_everything(eng)
        eng.dispose()


def test_setup_usd_still_works():
    eng, owner = _new_pending()
    try:
        card = door.act(eng, "set_up_company", {"name": "Dollar Co", "currency": "USD"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        books = door.books(eng)
        assert (books["company"], books["currency"], books["set_up"]) == ("Dollar Co", "USD", True)
        _play(eng, owner, "add_customer", {"name": "Acme Corporation"})
        _play(eng, owner, "add_item",
              {"name": "Copper Wire", "price": "28.00", "unit": "each", "kind": "service"})
        _, posted = _play(eng, owner, "create_invoice",
                          {"customer": "Acme Corporation",
                           "items": [{"item": "Copper Wire", "quantity": "2", "rate": "28.00"}]})
        assert posted["data"]["total"] == "56.00"
    finally:
        drop_everything(eng)
        eng.dispose()


def test_usd_three_places_still_refused_at_database_level():
    eng, owner = _new_pending()
    try:
        card = door.act(eng, "set_up_company", {"name": "Dollar Co", "currency": "USD"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        with eng.connect() as conn:
            ctx = company_ctx(conn)
            bank = ledger.account_by_number(ctx, "1100")["id"]
            first = ledger.post(ctx, ctx.today, "journal", new_id(),
                                [ledger.Line(bank, debit=Decimal("1.00")),
                                 ledger.Line(ledger.account_by_number(ctx, "4100")["id"],
                                             credit=Decimal("1.00"))])
            conn.commit()
            post_id = first.posting_id
            bad = dict(id=new_id(), company_id=ctx.company_id, posting_id=post_id, line_no=90,
                       account_id=bank, party_id=None, debit=Decimal("1.00"),
                       credit=Decimal("0.00"), currency="USD", rate=Decimal("1"),
                       functional_currency="USD", functional_debit=Decimal("1.001"),
                       functional_credit=Decimal("0.00"), kind="measured", dimension_set_id=None)
            # A euro line (the company's own currency is USD) whose functional amount has three places and
            # nothing else wrong: only the functional scale rule refuses it, by its own name on each edition.
            functional = dict(bad, currency="EUR", rate=Decimal("1.1"), debit=Decimal("1.00"),
                              functional_debit=Decimal("1.001"))
            with pytest.raises(IntegrityError, match="ck_entry_functional_debit_scale"):
                with conn.begin_nested():
                    conn.execute(m.ledger_entry.insert().values(**functional))
            # Three places in the euro amount itself, with a clean functional value: only the amount's scale rule.
            amount = dict(functional, debit=Decimal("1.001"), functional_debit=Decimal("1.00"))
            with pytest.raises(IntegrityError, match="ck_entry_debit_scale"):
                with conn.begin_nested():
                    conn.execute(m.ledger_entry.insert().values(**amount))
            conn.rollback()
    finally:
        drop_everything(eng)
        eng.dispose()


def test_minor_units_follow_each_currency_rounding():
    assert MINOR_UNITS["JPY"] == 0
    assert MINOR_UNITS["CLP"] == 0
    assert MINOR_UNITS["USD"] == 2
    assert MINOR_UNITS["EUR"] == 2
    assert MINOR_UNITS["GBP"] == 2
    assert MINOR_UNITS["KWD"] == 3
    assert MINOR_UNITS["BHD"] == 3
    assert MINOR_UNITS["CLF"] == 4
