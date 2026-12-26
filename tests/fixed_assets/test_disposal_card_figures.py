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
