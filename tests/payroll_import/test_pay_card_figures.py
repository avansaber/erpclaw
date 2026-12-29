"""The figures on the cards of a pay run: each row's text and the amounts recorded for it, in order."""
from __future__ import annotations

from test_pay_run_payments import RUN, _entry, _link, _paid_books, _propose
from test_pay_runs import ADDS, TYPED, _books, _map
from tests.card_figures import figures_of


def _rows(card, label: str):
    assert card.status == "card", card.text
    return figures_of(card.card, "lines", label)


def test_the_import_card_gives_each_account_row_and_the_total_their_figures(engine):
    b = _books(engine)
    _map(b, adds=ADDS)
    card = _propose(b, "import_pay_run", {
        "provider": "Acme Payroll", "run_id": "R-0101", "pay_date": "2026-10-15", "period_start": "2026-10-01",
        "period_end": "2026-10-15", "lines": TYPED})
    assert _rows(card, "6110 Salaries and Wages") == [("debit 5,000.00, credit 0.00", ["5000.00", "0.00"])]
    assert _rows(card, "2120 Accrued Payroll") == [("debit 0.00, credit 3,911.37", ["0.00", "3911.37"])]
    assert _rows(card, "Total") == [("5,382.51", ["5382.51"])]


def test_the_link_card_gives_the_amount_and_what_stays_open_their_figures(engine):
    b = _paid_books(engine)
    entry = _entry(b, debits=(("2120", "3911.37"),))
    card = _propose(b, "link_pay_run_payment", {"run": RUN, "entry": entry, "account": "2120", "amount": "3000"})
    assert _rows(card, "Amount") == [("3,000.00", ["3000.00"])]
    assert _rows(card, "Open after") == [("911.37", ["911.37"])]


def test_the_card_that_takes_a_link_back_gives_each_amount_its_figure(engine):
    b = _paid_books(engine)
    entry = _entry(b, debits=(("2120", "3911.37"),))
    _link(b, entry, amount="3000.00")
    card = _propose(b, "unlink_pay_run_payment", {"run": RUN, "entry": entry})
    assert _rows(card, "Amount") == [("3,000.00", ["3000.00"])]
    assert _rows(card, "Open after") == [("3,911.37", ["3911.37"])]
    assert _rows(card, "Total taken back") == [("3,000.00", ["3000.00"])]


def test_the_reversal_card_gives_the_total_its_figure(engine):
    b = _paid_books(engine)
    card = _propose(b, "reverse_pay_run", {"run": RUN})
    assert _rows(card, "Total") == [("5,382.51", ["5382.51"])]


def test_the_link_card_gives_what_was_paid_beyond_what_was_owed_its_figure(engine):
    b = _paid_books(engine)
    entry = _entry(b, debits=(("2120", "4000.00"),))
    card = _propose(b, "link_pay_run_payment", {"run": RUN, "entry": entry, "account": "2120",
                                                "amount": "3911.37", "rest": "more_than_owed"})
    assert _rows(card, "Amount") == [("3,911.37", ["3911.37"])]
    assert _rows(card, "Open after") == [("0.00", ["0.00"])]
    assert _rows(card, "More than owed") == [("88.63", ["88.63"])]
    assert "The other 88.63: more than owed." in dict(card.card["lines"])["Rest"]
