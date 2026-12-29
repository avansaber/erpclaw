"""At the till the sentence on an item's own price names the item and the tax of the line, as on an invoice."""
from tests.pos.test_item_tax_at_the_counter import LINE, counter


def test_the_till_names_the_item_and_the_tax_of_the_line(engine):
    c = counter(engine)
    c.play("set_item_tax", items=["Gift Wrap"], taxes=[{"tax": "Sales Tax"}])

    out = c.sale(lines=[dict(LINE, rate="2.00")], cash_tendered="50.00")
    assert out["kind"] == "posted", out
    words = "Gift Wrap: 2.00 is the item's own price, so Sales Tax comes on top (1.60 on this line)."
    assert out["data"]["tax_notes"] == [words]
    assert words in out["text"]
    assert ("Sales Tax on 20.00 = 1.60") in [(r["value"]) for r in out["data"]["invoice_rows"]]


def test_the_till_says_nothing_of_a_tax_at_zero(engine):
    c = counter(engine)
    c.play("set_item_tax", items=["Gift Wrap"], taxes=[{"tax": "Zero"}])

    out = c.sale(lines=[dict(LINE, rate="2.00")], cash_tendered="50.00")
    assert out["kind"] == "posted", out
    assert out["data"]["total"] == "20.00"
    assert "own price" not in out["text"] and "tax_notes" not in out["data"]
