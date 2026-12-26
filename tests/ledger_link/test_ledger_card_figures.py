"""The figures on the cards of a ledger file: the debits and the credits, each with its amount, in order."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import approvals, models as m
from erpclaw_core.money import fmt
from erpclaw_core.plugins import REGISTRY

from test_ledger_batches import _books, _map_all, _sale
from tests.card_figures import figures_of


def _posted_total(b, side: str) -> Decimal:
    column = {"debit": m.ledger_entry.c.functional_debit, "credit": m.ledger_entry.c.functional_credit}[side]
    with b.engine.connect() as conn:
        return sum((Decimal(value) for value in conn.scalars(select(column).where(
            m.ledger_entry.c.company_id == b.company))), Decimal(0))


def _rows(card, label):
    assert card.status == "card", card.text
    return figures_of(card.card, "lines", label)


def test_the_file_card_gives_the_debits_and_the_credits_their_figures(engine):
    b = _books(engine)
    _sale(b)
    _map_all(b)
    total = _posted_total(b, "debit")
    assert total == _posted_total(b, "credit") and total > 1000
    card = approvals.propose(b.engine, REGISTRY.contracts["make_ledger_batch"], {}, company_id=b.company)
    shown = fmt(total, "USD")
    assert "," in shown
    assert _rows(card, "Debits") == [(shown, [f"{total:.2f}"])]
    assert _rows(card, "Credits") == [(shown, [f"{total:.2f}"])]


def test_the_card_that_writes_a_file_again_gives_the_debits_and_the_credits_their_figures(engine):
    b = _books(engine)
    _sale(b)
    _map_all(b)
    _, made = b.run("make_ledger_batch")
    assert made.status == "committed", made.text
    _, confirmed = b.run("confirm_ledger_batch", batch=made.data["number"])
    assert confirmed.status == "committed", confirmed.text
    total = _posted_total(b, "debit")
    card = approvals.propose(b.engine, REGISTRY.contracts["export_ledger_batch_again"],
                             {"batch": made.data["number"]}, company_id=b.company)
    shown = fmt(total, "USD")
    assert _rows(card, "Debits") == [(shown, [f"{total:.2f}"])]
    assert _rows(card, "Credits") == [(shown, [f"{total:.2f}"])]
