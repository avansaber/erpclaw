"""The figures on the card that bills project time: each row's text and the amounts recorded for it, in order."""
from test_project_billing import BILL, harbor  # noqa: F401
from tests.card_figures import row_figures


def test_the_billing_card_gives_the_tax_row_its_figures(harbor):  # noqa: F811
    card = harbor.card("bill_project_time", **BILL)
    assert row_figures(harbor.engine, card["card_id"], "Tax") == [("VAT on 960.00 = 96.00", ["960.00", "96.00"])]
    assert row_figures(harbor.engine, card["card_id"], "Total") == [("1,056.00 USD", ["1056.00"])]
