"""Posting types come from the manifests' declarations: protected or movable,
with the words of the refusal.

A voucher type that no plugin declares is protected: with an owner, the
refusal names the owner's title; with no owner, it names a document. A
declared movable type moves. A reversal keeps its own refusal.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import service_plugins as sp
from erpclaw_core import door, ledger
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY, Plugin, load_plugins

#: A cost paid from the bank, on the base books' chart: Rent against Bank.
LINES = [("6100", "45.00", "0.00"), ("1100", "0.00", "45.00")]
#: The mirror of LINES.
MIRROR = [("1100", "45.00", "0.00"), ("6100", "0.00", "45.00")]


def post(eng, day, voucher_type, voucher_id, spec):
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        lines = [ledger.Line(ledger.account_by_number(ctx, number)["id"], debit=Decimal(debit),
                             credit=Decimal(credit))
                 for number, debit, credit in spec]
        return ledger.post(ctx, date.fromisoformat(day), voucher_type, voucher_id, lines)


def move(eng, voucher):
    """Ask to move line 1 of the voucher to Office Supplies."""
    return door.act(eng, "recategorize_transaction",
                    {"voucher": voucher, "line": 1, "account": "6300"}, door.person(eng))


def _orchard() -> Plugin:
    return Plugin(
        manifest=sp.manifest("orchard", voucher_types=["plot_harvest"]),
        kind="business-module", title="Orchard", adds="Fruit trees.",
        artifact_digest="0" * 64)


def test_a_voucher_type_that_no_plugin_declares_is_protected(base_books):
    load_plugins()
    post(base_books, "2026-01-09", "mystery_work", "MYS-2026-00001", LINES)
    out = move(base_books, "MYS-2026-00001")
    assert out["kind"] == "refusal", out
    assert out["code"] == "document_has_undo", out
    assert out["text"] == ("MYS-2026-00001 is a document; to fix it, undo that document "
                           "and record it again."), out


def test_an_undeclared_type_with_an_owner_names_the_owners_title(base_books, monkeypatch):
    load_plugins()
    sp.register(monkeypatch, _orchard())
    assert "plot_harvest" not in REGISTRY.plugins["orchard"].manifest.posting_types
    post(base_books, "2026-01-09", "plot_harvest", "ORC-2026-00001", LINES)
    out = move(base_books, "ORC-2026-00001")
    assert out["kind"] == "refusal", out
    assert out["code"] == "document_has_undo", out
    assert out["text"] == ("ORC-2026-00001 is a document of Orchard; to fix it, undo that document "
                           "and record it again."), out


def test_a_declared_movable_type_moves(base_books):
    load_plugins()
    assert REGISTRY.plugins["purchases"].manifest.posting_types["supplier_bill"].moves == "movable"
    post(base_books, "2026-01-09", "supplier_bill", "BILL-2026-00001", LINES)
    card = move(base_books, "BILL-2026-00001")
    assert card["kind"] == "card", card


def test_a_reversal_keeps_its_refusal(base_books):
    load_plugins()
    post(base_books, "2026-01-09", "journal", "JE-2026-00004", LINES)
    post(base_books, "2026-01-10", "journal:reversal", "JE-2026-00005", MIRROR)
    out = move(base_books, "JE-2026-00005")
    assert out["kind"] == "refusal", out
    assert out["code"] == "close_not_reclassified", out


def test_a_posting_that_reverses_another_keeps_its_refusal(base_books):
    load_plugins()
    first = post(base_books, "2026-01-09", "journal", "JE-2026-00004", LINES)
    with base_books.begin() as conn:
        made = ledger.reverse(company_ctx(conn), first.posting_id, date(2026, 1, 10))
    out = move(base_books, str(made.seq))
    assert out["kind"] == "refusal", out
    assert out["code"] == "close_not_reclassified", out
