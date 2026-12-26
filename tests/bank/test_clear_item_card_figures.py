"""The row "Budget left" on the card that takes an old item off the list: its text and its amount, in order."""
from sqlalchemy import select

from erpclaw_core import models as m
from test_clear_item_and_reopen import _card, _done, _file, _money, _reconcile, books  # noqa: F401
from tests.card_figures import row_figures

OLD_DEPOSIT = {"date": "2025-12-28", "number": "882", "amount": "300.00"}


def _expense_leaf(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.account.c.number).where(
            m.account.c.root_type == "expense", m.account.c.is_group.is_(False)).order_by(
            m.account.c.number).limit(1)).scalar_one()


def test_the_card_of_an_old_deposit_taken_off_gives_the_budget_row_its_figure(books):  # noqa: F811
    engine, owner = books
    _money(engine, owner, "1000.00", "2026-01-05")
    _file(engine, owner, "jan.csv", [("2026-01-05", "1000.00", "DEPOSIT")])
    _done(engine, owner, "reconcile_account", _reconcile("jan.csv", "2026-01-31", "700.00",
                                                          old_items=[OLD_DEPOSIT]))
    expense = _expense_leaf(engine)
    _done(engine, owner, "set_budget", {"account": expense, "year": 2026, "action": "warn",
                                        "months": ["0", "1000.00"] + ["0"] * 10})
    card = _card(engine, owner, "clear_bank_item", {"account": "1120", "item": "old.1", "to_account": expense,
                                                    "date": "2026-02-10"})
    (text, figures), = row_figures(engine, card["card_id"], "Budget left")
    assert figures == ["700.00"] and text.startswith("700.00 for ")
