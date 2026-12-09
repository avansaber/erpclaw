"""Near names: an open item posts to a customer only when the file's name is that customer's name.

A file name that only comes near a customer's name ("Browne Ltd" beside "Brown & Co") is never
posted silently: the card refuses with the two ways on, with the same code and words as the
commit, and the party map says which customer the file name means, or that it is a new one.
"""
from __future__ import annotations

import pytest

from erpclaw_core import masters
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, load_plugins

from erpclaw_move_in.open_items import ImportOpenBills, ImportOpenInvoices

from open_items_helpers import (BILL_MAP, BILLS, INVOICE_MAP, INVOICES, approve, batches, hold_csv,
                                ledger_lines, open_items_module, prepare, propose, refuse, run)

NEAR_TEXT = ("Row 2: Browne Ltd is not a customer's name, but it is near Brown & Co. "
             "Is it Brown & Co, or a new customer?")

NEAR_CSV = ("Cust,Old,Orig,Due,Amt\n"
            "Browne Ltd,QB-301,2025-12-10,2026-01-09,120.00\n")


def _args(**over):
    args = {"file": "near.csv", "source": "spreadsheet", "column_map": dict(INVOICE_MAP)}
    args.update(over)
    return args


def _books_with_brown(engine) -> None:
    """The demo books with a customer Brown & Co, and a held file with one row for Browne Ltd."""
    prepare(engine)
    run(engine, "add_customer", {"name": "Brown & Co"})
    hold_csv(engine, "owner", "near.csv", NEAR_CSV.encode())


def _customer_names(engine) -> set[str]:
    with engine.connect() as conn:
        return {row["name"] for row in masters.customers(company_ctx(conn))}


def _lines(card_dict: dict, label: str) -> list[str]:
    return [text for each_label, text in card_dict["lines"] if each_label == label]


def _commit_refusal(engine, side: str, args: dict) -> Refusal:
    """The commit's own refusal for the same file, called straight, with nothing kept."""
    module = open_items_module()
    commit = (module.commit_import_open_invoices if side == INVOICES
              else module.commit_import_open_bills)
    model = ImportOpenInvoices if side == INVOICES else ImportOpenBills
    with pytest.raises(Refusal) as caught:
        with engine.begin() as conn:
            commit(company_ctx(conn), model(**args), "near")
    return caught.value


def _same_refusal(card: Refusal, commit: Refusal) -> None:
    assert (card.code, card.message, card.options, card.data) == (
        commit.code, commit.message, commit.options, commit.data)


def test_card_refuses_a_near_name_with_both_choices(engine):
    _books_with_brown(engine)
    before = ledger_lines(engine)
    caught = refuse(engine, INVOICES, _args())
    assert caught.code == "party_near_match"
    assert caught.message == NEAR_TEXT
    assert caught.options == ["Brown & Co", "add Browne Ltd as new"]
    assert caught.data["field"] == "party_map"
    assert caught.data["file_name"] == "Browne Ltd"
    assert caught.data["choices"] == [{"label": "Brown & Co", "ref": "Brown & Co"},
                                      {"label": "add Browne Ltd as new", "ref": "new"}]
    assert ledger_lines(engine) == before
    assert batches(engine) == []
    assert "Browne Ltd" not in _customer_names(engine)


def test_card_and_commit_refuse_a_near_name_with_the_same_code_and_words(engine):
    _books_with_brown(engine)
    before = ledger_lines(engine)
    caught = refuse(engine, INVOICES, _args())
    _same_refusal(caught, _commit_refusal(engine, INVOICES, _args()))
    assert ledger_lines(engine) == before
    assert batches(engine) == []
    assert "Browne Ltd" not in _customer_names(engine)


def test_card_with_two_near_names_refuses_on_the_first_and_counts_no_card(engine):
    prepare(engine)
    run(engine, "add_customer", {"name": "Brown & Co"})
    hold_csv(engine, "owner", "two.csv", ("Cust,Old,Orig,Due,Amt\n"
                                         "Hooli,QB-300,2025-12-10,2026-01-09,50.00\n"
                                         "Browne Ltd,QB-301,2025-12-10,2026-01-09,120.00\n"
                                         "Browne Ltd,QB-302,2025-12-11,2026-01-10,80.00\n").encode())
    caught = refuse(engine, INVOICES, _args(file="two.csv"))
    assert caught.code == "party_near_match"
    assert caught.message == ("Row 3: Browne Ltd is not a customer's name, but it is near Brown & Co. "
                              "Is it Brown & Co, or a new customer?")
    assert "The card lists" not in caught.message
    assert caught.options == ["Brown & Co", "add Browne Ltd as new"]
    _same_refusal(caught, _commit_refusal(engine, INVOICES, _args(file="two.csv")))


def test_party_map_to_the_customer_posts_to_it_and_the_card_shows_both_names(engine):
    _books_with_brown(engine)
    card = propose(engine, INVOICES, _args(
        party_map=[{"file_name": "Browne Ltd", "party": "Brown & Co"}]))
    assert card.status == "card", card.text
    assert _lines(card.card, "Near names") == []
    assert any("Browne Ltd" in text and "Brown & Co" in text
               for _, text in card.card["lines"]), card.card["lines"]
    assert "1200 Accounts Receivable — Brown & Co: debit" in card.card["books"][0]
    out = approve(engine, card)
    assert out.status == "committed", (out.status, out.text)
    assert ledger_lines(engine)[-2:] == [
        {"account": "1200", "name": "Accounts Receivable", "side": "debit",
         "amount": "120.00", "party": "Brown & Co"},
        {"account": "1910", "name": "Temporary Opening", "side": "credit", "amount": "120.00"},
    ]
    assert "Browne Ltd" not in _customer_names(engine)


def test_party_map_new_adds_the_file_name_as_a_customer(engine):
    _books_with_brown(engine)
    card = propose(engine, INVOICES, _args(
        party_map=[{"file_name": "Browne Ltd", "party": "new"}]))
    assert card.status == "card", card.text
    assert _lines(card.card, "Near names") == []
    assert card.card["warnings"] == [
        "Browne Ltd is not a customer yet; approving this card adds it as one."]
    out = approve(engine, card)
    assert out.status == "committed", (out.status, out.text)
    assert {"Brown & Co", "Browne Ltd"} <= _customer_names(engine)
    assert ledger_lines(engine)[-2:] == [
        {"account": "1200", "name": "Accounts Receivable", "side": "debit",
         "amount": "120.00", "party": "Browne Ltd"},
        {"account": "1910", "name": "Temporary Opening", "side": "credit", "amount": "120.00"},
    ]


def test_both_imports_take_the_party_map():
    load_plugins()
    for tool in (INVOICES, BILLS):
        properties = REGISTRY.contracts[tool].tool_schema()["function"]["parameters"]["properties"]
        assert list(properties) == ["file", "source", "column_map", "create_missing", "date_format",
                                    "party_map"], (tool, list(properties))


def test_a_name_equal_but_for_case_posts_and_the_card_shows_both_names(engine):
    prepare(engine)
    run(engine, "add_customer", {"name": "Brown & Co"})
    hold_csv(engine, "owner", "case.csv", ("Cust,Old,Orig,Due,Amt\n"
                                          "BROWN & CO,QB-302,2025-12-10,2026-01-09,120.00\n").encode())
    card = propose(engine, INVOICES, _args(file="case.csv"))
    assert card.status == "card", card.text
    assert _lines(card.card, "Near names") == []
    assert any("BROWN & CO as Brown & Co" in text for _, text in card.card["lines"]), card.card["lines"]
    out = approve(engine, card)
    assert out.status == "committed", (out.status, out.text)
    assert ledger_lines(engine)[-2]["party"] == "Brown & Co"


def test_a_near_supplier_name_asks_and_the_party_map_answers(engine):
    prepare(engine)
    hold_csv(engine, "owner", "sup.csv", ("supplier,old_number,original_date,due_date,open_amount\n"
                                         "Initech Suply,B-901,2025-12-10,2026-01-09,75.00\n").encode())
    args = {"file": "sup.csv", "source": "spreadsheet", "column_map": dict(BILL_MAP)}
    before = ledger_lines(engine)
    caught = refuse(engine, BILLS, args)
    assert caught.code == "party_near_match"
    assert caught.message == ("Row 2: Initech Suply is not a supplier's name, but it is near "
                              "Initech Supply. Is it Initech Supply, or a new supplier?")
    assert caught.options == ["Initech Supply", "add Initech Suply as new"]
    _same_refusal(caught, _commit_refusal(engine, BILLS, args))
    assert ledger_lines(engine) == before
    card = propose(engine, BILLS, {**args, "party_map": [
        {"file_name": "Initech Suply", "party": "Initech Supply"}]})
    assert card.status == "card", card.text
    out = approve(engine, card)
    assert out.status == "committed", (out.status, out.text)
    assert ledger_lines(engine)[-1] == {"account": "2100", "name": "Accounts Payable", "side": "credit",
                                        "amount": "75.00", "party": "Initech Supply"}
