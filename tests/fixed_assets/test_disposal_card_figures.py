"""The rows of the cards that dispose of an asset: each figure stands in the card's amounts, in the order of the text."""
from tests.budgets.scenarios import act, approve, save
from tests.card_figures import row_figures


def _press(books):
    from tests.fixed_assets.scenarios import category_name

    category = category_name(books)
    source = save(books, "record_journal", date="2026-01-15", lines=[
        {"account": "1430", "debit": "3600.00"}, {"account": "1100", "credit": "3600.00"}])
    asset = save(books, "add_asset", category=category, source_document=source["number"],
                 name="Press", in_use_date="2026-01-15")["number"]
    save(books, "make_depreciation_schedule", asset=asset)
    return asset


def _sell(books, asset, proceeds):
    save(books, "add_account", number="4900", parent="4000", name="Gain on sale")
    return act(books, "dispose_asset", asset=asset, disposal_date="2026-03-10", kind="sell",
               proceeds_account="1100", proceeds_amount=proceeds, gain_loss_account="4900")


def test_a_sale_card_lists_the_figures_of_its_rows(base_books):
    asset = _press(base_books)
    card = _sell(base_books, asset, "3500.00")
    assert card["kind"] == "card", card
    ids = card["card_id"]
    assert row_figures(base_books, ids, "Accumulated depreciation") == [("232.26 USD", ["232.26"])]
    assert row_figures(base_books, ids, "Proceeds") == [("3,500.00 USD", ["3500.00"])]
    assert row_figures(base_books, ids, "Gain") == [("132.26 USD", ["132.26"])]


def test_a_sale_below_book_value_lists_its_loss(base_books):
    asset = _press(base_books)
    card = _sell(base_books, asset, "3000.00")
    assert row_figures(base_books, card["card_id"], "Loss") == [("367.74 USD", ["367.74"])]


def test_the_card_that_reverses_a_disposal_lists_its_amount(base_books):
    asset = _press(base_books)
    approve(base_books, _sell(base_books, asset, "3500.00"))
    card = act(base_books, "reverse_asset_disposal", asset=asset, reversal_date="2026-03-10")
    assert card["kind"] == "card", card
    assert row_figures(base_books, card["card_id"], "Amount") == [("3,732.26 USD", ["3732.26"])]


def _schedule_to(books, asset, day):
    """What the asset's own schedule depreciates up to and including the day, read from its schedule lines."""
    from decimal import Decimal

    from sqlalchemy import select

    from erpclaw_fixed_assets.tables import asset as asset_table, schedule_line

    with books.connect() as conn:
        asset_id = conn.scalar(select(asset_table.c.id).where(asset_table.c.number == asset))
        amounts = conn.scalars(select(schedule_line.c.amount).where(
            schedule_line.c.asset_id == asset_id, schedule_line.c.date <= day,
            schedule_line.c.status.in_(("planned", "posted"))))
        return sum((Decimal(amount) for amount in amounts), Decimal(0))


def test_a_scrap_card_lists_the_loss_it_shows_as_the_book_value(base_books):
    from datetime import date
    from decimal import Decimal

    asset = _press(base_books)
    save(base_books, "add_account", number="6950", parent="6000", name="Loss on scrap")
    card = act(base_books, "dispose_asset", asset=asset, disposal_date="2026-02-28", kind="scrap",
               gain_loss_account="6950")
    assert card["kind"] == "card", card
    ids = card["card_id"]
    depreciated = _schedule_to(base_books, asset, date(2026, 2, 28))
    assert depreciated > 0
    loss = Decimal("3600.00") - depreciated
    assert row_figures(base_books, ids, "Accumulated depreciation") == [(f"{depreciated:,.2f} USD", [f"{depreciated:.2f}"])]
    assert row_figures(base_books, ids, "Loss") == [(f"{loss:,.2f} USD", [f"{loss:.2f}"])]
    assert row_figures(base_books, ids, "Book value") == row_figures(base_books, ids, "Loss")
    assert row_figures(base_books, ids, "Gain") == []
    posted = approve(base_books, card)
    assert posted["data"]["gain_loss"] == f"-{loss:.2f}" and posted["data"]["book_value"] == f"{loss:.2f}"
    assert posted["data"]["accumulated"] == f"{depreciated:.2f}"
