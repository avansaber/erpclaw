"""The figures on the cards of the till: each row's text and the amounts recorded for it, in order."""
from tests.card_figures import row_figures
from tests.pos.scenarios import Counter


def _rows(c, card, label):
    assert card["kind"] == "card", card
    return row_figures(c.engine, card["card_id"], label)


def test_a_sale_card_gives_its_tax_and_total_rows_their_figures(engine):
    c = Counter(engine).start()
    card = c.sale(lines=[dict(item="Gift Wrap", quantity="3", rate="10.00")])
    assert _rows(c, card, "Tax") == [("Sales Tax on 30.00 = 2.40", ["30.00", "2.40"])]
    assert _rows(c, card, "Total") == [("32.40 USD", ["32.40"])]


def test_a_sale_over_a_thousand_reads_its_total_as_the_amount_does(engine):
    c = Counter(engine).start()
    card = c.sale(lines=[dict(item="Gift Wrap", quantity="120", rate="10.00")], cash_tendered="1500.00")
    assert _rows(c, card, "Tax") == [("Sales Tax on 1,200.00 = 96.00", ["1200.00", "96.00"])]
    assert _rows(c, card, "Total") == [("1,296.00 USD", ["1296.00"])]


def test_a_sale_with_a_discount_gives_the_discount_its_amount_and_its_percent(engine):
    c = Counter(engine).start()
    card = c.sale(lines=[dict(item="Gift Wrap", quantity="3", rate="10.00")], discount_percent="10")
    assert _rows(c, card, "Discount") == [("3.00 USD (10%)", ["3.00", "10"])]
    assert _rows(c, card, "Total") == [("29.16 USD", ["29.16"])]


def test_a_return_card_gives_the_credit_rows_their_figures(engine):
    c = Counter(engine).start()
    sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="3", rate="10.00")]))["data"]
    card = c.act("return_counter_sale", sale=sale["number"], items=[dict(item="Gift Wrap", quantity="1")],
                 tender="cash")
    assert _rows(c, card, "Untaxed") == [("10.00 USD", ["10.00"])]
    assert _rows(c, card, "Tax") == [("Sales Tax on 10.00 = 0.80", ["10.00", "0.80"])]
    assert _rows(c, card, "Total credit") == [("10.80 USD", ["10.80"])]
