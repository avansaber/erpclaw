"""Each posted line named by its document's number, through every app's number lookup.

The transaction list and the general ledger list one use, `*.voucher_numbers?`: every loaded app that declares a
`voucher_numbers` service answers for the voucher types it lists, first owner in registry order, with no line per
app in the readers' manifests. A switched-off app answers nothing, so its lines keep each reader's fallback, and
the ledger says once which apps are off. The same lookups find the posting a number names. The use names that
one service only, and only as optional. Made-up books through the door: the demo books, and the provider-results
books of the payments tests.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import select

import service_plugins as sp  # tests/ is on the path (pytest rootdir)
from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import (REGISTRY, Plugin, PluginRefused, Registry, call_service, declares_service,
                                  disable_plugin)
from erpclaw_transactions.listing import resolve_posting

sys.path.append(str(Path(__file__).resolve().parent / "payments_results"))
from results_support import (add_customer, add_item, finding_row, make_invoice, plant_finding,  # noqa: E402
                             plant_link, post_results, set_up_provider)
from results_support import stage as stage  # noqa: E402,F401  (the provider-results books)

SUPPLIER = "Copperline Metals"
TODAY = {"kind": "from_to", "start": "2026-10-26", "end": "2026-10-26"}
SPAN = {"kind": "from_to", "start": "2025-01-01", "end": "2026-10-26"}
YEAR = {"kind": "year", "year": 2026}
FEES, CLEARING = "6310", "1195"
OFF_NOTE = "Document numbers are not shown: the {} app is switched off."
WILDCARD = "*.voucher_numbers?"


def _post(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(eng, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def _read(eng, owner, action, fields):
    out = door.act(eng, action, fields, owner)
    assert out["kind"] == "read", out
    return out


def _listed(eng, owner, **fields) -> list[str]:
    return [row["voucher"] for row in _read(eng, owner, "list_transactions", fields)["data"]["rows"]]


def _ledger(eng, owner, **fields) -> dict:
    return _read(eng, owner, "get_report", {"report": "general_ledger", **fields})


def _ledger_labels(eng, owner, **fields) -> list[str]:
    return [line["voucher"] for line in _ledger(eng, owner, **fields)["data"]["lines"]]


def _voucher_id(eng, voucher_type) -> str:
    """The voucher id of the latest posting of that type."""
    with eng.connect() as conn:
        return conn.execute(select(m.posting.c.voucher_id).where(
            m.posting.c.voucher_type == voucher_type).order_by(m.posting.c.seq.desc())).scalars().first()


def _debit_account(eng, voucher_type) -> str:
    """The account number of the posting's first debit line."""
    le, p, a = m.ledger_entry, m.posting, m.account
    with eng.connect() as conn:
        rows = conn.execute(select(a.c.number, le.c.functional_debit).select_from(
            le.join(p, p.c.id == le.c.posting_id).join(a, a.c.id == le.c.account_id)).where(
            p.c.voucher_type == voucher_type).order_by(le.c.line_no)).all()
    return next(row.number for row in rows if row.functional_debit)


def _resolved(eng, number) -> tuple[str, str]:
    with eng.connect() as conn:
        found = resolve_posting(company_ctx(conn), number)
    return found["voucher_type"], found["voucher_id"]


def _unresolved(eng, number) -> Refusal:
    with eng.connect() as conn, pytest.raises(Refusal) as caught:
        resolve_posting(company_ctx(conn), number)
    return caught.value


# --- the provider fee: from the fallback to its payment's number ---------------------------------------------------


def test_a_fee_line_shows_its_payment_number(stage, monkeypatch):
    """Tests 1 and 4. A paid invoice with its provider fee posted: the transaction list and the general ledger name
    the fee line by the invoice's payment number, never the finding id and never type plus first 8; the provider's
    reference finds the fee posting, and the payment number still finds the payment posting. Then the fee, a
    document with its own undo, is refused by name, and with payments switched off the fee line falls back and the
    ledger says so once."""
    engine, owner = stage
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    invoice = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", invoice, "Hooli", "135.00")
    finding_id = plant_finding(engine, "stripe", "paid", "cs_label", "135.00", charge="ch_label",
                               link_id=link_id, invoice=invoice, fee="4.22")
    post_results(engine, owner)
    pay = finding_row(engine, finding_id)["posted_ref"]
    assert pay.startswith("PAY-"), pay

    listed = _read(engine, owner, "list_transactions", {"account": FEES, "period": YEAR})
    assert [row["voucher"] for row in listed["data"]["rows"]] == [pay]
    assert pay in listed["text"] and finding_id not in listed["text"]
    ledger = _ledger(engine, owner, account=FEES, period=YEAR)
    assert [line["voucher"] for line in ledger["data"]["lines"]] == [pay]
    assert f"provider_fee {finding_id[:8]}" not in ledger["text"]
    assert "Document numbers are not shown" not in ledger["text"]
    # The clearing account holds the payment (named by sales) and the fee (named by payments): one number.
    assert _listed(engine, owner, account=CLEARING, period=YEAR) == [pay, pay]
    assert _ledger_labels(engine, owner, account=CLEARING, period=YEAR) == [pay, pay]

    assert _resolved(engine, "cs_label") == ("provider_fee", finding_id)
    assert _resolved(engine, "ch_label") == ("provider_fee", finding_id)
    assert _resolved(engine, pay) == ("sales_payment", _voucher_id(engine, "sales_payment"))
    refused = door.act(engine, "recategorize_transaction",
                       {"voucher": "cs_label", "line": 1, "account": "6300"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "document_has_undo"), refused

    with engine.begin() as conn:
        disable_plugin(conn, "payments")
    assert _listed(engine, owner, account=FEES, period=YEAR) == [finding_id]
    ledger = _ledger(engine, owner, account=CLEARING, period=YEAR)
    assert [line["voucher"] for line in ledger["data"]["lines"]] == [pay, f"provider_fee {finding_id[:8]}"]
    assert ledger["text"].splitlines().count(OFF_NOTE.format("payments")) == 1
    gone = _unresolved(engine, "cs_label")
    assert (gone.code, gone.message) == ("voucher_unknown", "I can't find cs_label in these books.")


# --- every numbered type keeps its label ---------------------------------------------------------------------------


def _stock_ready(eng, owner):
    """A default warehouse, a serial-tracked pump and a spool kept in stock, and a supplier."""
    from erpclaw_stock import service as stock

    with eng.begin() as conn:
        stock.create_warehouse(company_ctx(conn), "Main Store", default=True)
    for name, marks in (("Pump", {"serial_tracked": True}), ("Copper Spool", {})):
        _post(eng, owner, "add_item", {"name": name, "price": "250.00", "unit": "each", "kind": "stock",
                                       "valuation_method": "fifo", **marks})
    _post(eng, owner, "add_supplier", {"name": SUPPLIER})


def _received(eng, owner, serial):
    return door.act(eng, "record_goods_received", {
        "supplier": SUPPLIER, "warehouse": "Main Store", "settlement": "still_owed",
        "lines": [{"item": "Pump", "quantity": "1", "rate": "180.00", "first_serial": serial, "serial_count": 1}]},
        owner)


def test_each_numbered_type_keeps_its_label(engine):
    """Tests 2, 3, 5 and 7. On the demo books, one posting each of an opening stock, a goods receipt, an invoice
    selling a serial, a bill, an expense, a supplier payment, a journal and a transfer: both reads name every line
    by its document's number, the journal and the transfer by the whole number they post under. The serial, sold on
    the invoice, is refused on a new receipt naming the invoice's number. Then, with expenses switched off, the
    expense line falls back (its id in the list, its type plus first 8 in the ledger), the ledger says so once, its
    number finds no posting, and a ledger page with no expense line says nothing."""
    owner = door.person(engine)
    _stock_ready(engine, owner)
    opening = _post(engine, owner, "record_opening_stock", {"lines": [
        {"item": "Copper Spool", "warehouse": "Main Store", "quantity": "2", "rate": "20.00"}]})["data"]["number"]
    received = _received(engine, owner, "P-101")
    assert received["kind"] == "card", received
    goods = door.approve(engine, received["card_id"], received["digest"], owner)["data"]["number"]
    invoice = _post(engine, owner, "create_invoice", {
        "customer": "Hooli", "items": [{"item": "Pump", "quantity": "1", "serial": "P-101"}]})["data"]["number"]
    bill = _post(engine, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "6100", "amount": "250.00"}]})["data"]["number"]
    expense = _post(engine, owner, "record_expense", {"amount": "45.00", "account": "6300"})["data"]["number"]
    payment = _post(engine, owner, "pay_supplier", {"supplier": SUPPLIER, "amount": "250.00"})["data"]["number"]
    journal = _post(engine, owner, "record_journal", {"date": "2026-10-26", "lines": [
        {"account": "6200", "debit": "30.00"}, {"account": "1100", "credit": "30.00"}]})["data"]["number"]
    _post(engine, owner, "add_account", {"name": "Cash", "parent": "1000", "number": "1110"})
    _post(engine, owner, "change_account", {"account": "1110", "role": "bank"})
    transfer = _post(engine, owner, "record_transfer",
                     {"source": "1100", "destination": "1110", "amount": "100.00"})["data"]["number"]
    assert _voucher_id(engine, "journal") == journal and _voucher_id(engine, "transfer") == transfer

    today = {goods, invoice, bill, expense, payment, journal, transfer}
    assert set(_listed(engine, owner, period=TODAY)) == today
    ledger = _ledger(engine, owner, period=TODAY)
    assert {line["voucher"] for line in ledger["data"]["lines"]} == today
    assert "Document numbers are not shown" not in ledger["text"]
    store = _debit_account(engine, "stock_opening")
    assert _listed(engine, owner, account=store, period=SPAN)[:2] == [opening, goods]
    assert _ledger_labels(engine, owner, account=store, period=SPAN)[:2] == [opening, goods]
    for number, voucher_type in ((goods, "stock_goods_received"), (invoice, "sales_invoice"),
                                 (bill, "supplier_bill"), (expense, "supplier_expense"),
                                 (payment, "supplier_payment"), (journal, "journal"), (transfer, "transfer")):
        assert _resolved(engine, number) == (voucher_type, _voucher_id(engine, voucher_type))

    again = _received(engine, owner, "P-101")
    assert (again["kind"], again["code"]) == ("refusal", "serial_sold"), again
    assert again["text"] == f"P-101 was sold on {invoice}; a serial number is never used again."

    expense_id = _voucher_id(engine, "supplier_expense")
    with engine.begin() as conn:
        disable_plugin(conn, "expenses")
    assert _listed(engine, owner, account="6300", period=TODAY) == [expense_id]
    ledger = _ledger(engine, owner, account="6300", period=TODAY)
    assert [line["voucher"] for line in ledger["data"]["lines"]] == [f"supplier_expense {expense_id[:8]}"]
    assert ledger["text"].splitlines().count(OFF_NOTE.format("expenses")) == 1
    assert ledger["text"].count("Document numbers are not shown") == 1
    whole = _ledger(engine, owner, period=TODAY)
    assert {line["voucher"] for line in whole["data"]["lines"]} == today - {expense} | {
        f"supplier_expense {expense_id[:8]}"}
    assert whole["text"].count("Document numbers are not shown") == 1
    assert set(_listed(engine, owner, period=TODAY)) == today - {expense} | {expense_id}
    gone = _unresolved(engine, expense)
    assert (gone.code, gone.message) == ("voucher_unknown", f"I can't find {expense} in these books.")
    payable = _ledger(engine, owner, account="2100", period=TODAY)
    assert {line["voucher"] for line in payable["data"]["lines"]} == {goods, bill, payment}
    assert "Document numbers are not shown" not in payable["text"]


# --- the use: one suffix, optional only ------------------------------------------------------------------------------


def _reader(uses, voucher_types=()) -> Plugin:
    return Plugin(manifest=sp.manifest("label_reader", uses=uses, voucher_types=list(voucher_types)),
                  kind="business-module", contracts=[], artifact_digest="0" * 64)


def _call_refused(eng, caller, name, inp) -> str:
    with eng.connect() as conn, pytest.raises(Refusal) as caught:
        call_service(company_ctx(conn), caller, name, inp)
    return caught.value.code


def test_the_wildcard_declares_one_suffix_only(engine):
    """Test 6. Both readers list the one wildcard use and no app's lookup by name. It declares every loaded app's
    `voucher_numbers` and nothing else: a write service is still undeclared, and so is a lookup no loaded app
    offers. A loaded app that is not switched on is never asked. Its one shape is `*.voucher_numbers?`; with no
    `?`, on another service, or beside a named lookup it is refused. It loads with no dependency, and a second owner
    of a voucher type is still refused."""
    for reader in ("transactions", "reports"):
        uses = REGISTRY.plugins[reader].manifest.uses
        assert WILDCARD in uses
        assert [u for u in uses if u.partition(".")[2] == "voucher_numbers?" and u != WILDCARD] == []
    lookups = sorted(n for n in REGISTRY.services if n.partition(".")[2] == "voucher_numbers")
    assert "payments.voucher_numbers" in lookups
    assert all(declares_service("transactions", n) for n in lookups)
    assert declares_service("transactions", "sales.make_invoice") is False
    assert declares_service("transactions", "ghost.voucher_numbers") is False
    assert _call_refused(engine, "transactions", "sales.make_invoice", {}) == "undeclared_service"
    assert _call_refused(engine, "transactions", "ghost.voucher_numbers", {"pairs": []}) == "undeclared_service"
    assert _call_refused(engine, "transactions", "*.voucher_numbers", {"pairs": []}) == "undeclared_service"
    with engine.connect() as conn:
        assert call_service(company_ctx(conn), "transactions", "sales.voucher_numbers", {"pairs": []}) == {
            "numbers": [], "posting": None}
        disable_plugin(conn, "expenses")  # left uncommitted: the connection rolls back on close
        with pytest.raises(Refusal) as caught:
            call_service(company_ctx(conn), "transactions", "expenses.voucher_numbers", {"pairs": []})
        assert caught.value.code == "plugin_not_enabled"

    for uses in (["*.voucher_numbers"], ["*.open_invoices?"], ["*.voucher_numbers??"],
                 [WILDCARD, "sales.voucher_numbers?"], ["sales.voucher_numbers", WILDCARD]):
        with pytest.raises(ValidationError):
            sp.manifest("label_reader", uses=uses)
    loaded = [REGISTRY.plugins[n] for n in REGISTRY.order]
    Registry().fill(loaded + [_reader([WILDCARD])])
    with pytest.raises(PluginRefused, match="voucher type"):
        Registry().fill(loaded + [_reader([WILDCARD], ["sales_invoice"])])
