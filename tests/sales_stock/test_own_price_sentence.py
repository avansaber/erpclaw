"""The sentence on an item's own price names the item and the tax of the line, the figure in the row of the item.

Stark Manufacturing in USD, posting limit 500.00: Steel Beam at 50.00. "VAT in" is 10% in the price (a pair with "VAT"
on the beam), "VAT" is 10% on top, "Zero" is 0%.
"""
from __future__ import annotations

from sqlalchemy import update

from erpclaw_tax.tables_rates import tax_rate

from tests.sales_stock.test_bill_delivered_order import (_approve, _card, _post, _warnings,
                                                         books)  # noqa: F401 (the books fixture)
from tests.sales_stock.test_invoice_item_tax import _draft, _hold, _invoice, _taxes
from tests.sales_stock.test_second_issue_asks import _limit, _within


def _item_row(card_or_out) -> str:
    return next(r["value"] for r in card_or_out["rows"] if r["label"] == "Item")


def _add(eng, owner, name: str, rate: str, included: bool) -> None:
    _post(eng, owner, "add_tax_rate", {"name": name, "kind": "sale", "rate": rate, "price_included": included})


def _said(out) -> list[str]:
    return out["data"].get("tax_notes", [])


def test_three_pieces_say_the_tax_of_the_line_and_name_the_item(books):
    eng, owner = books
    _taxes(eng, owner, "VAT", "VAT in")
    _hold(eng, owner, ["Steel Beam"], ["VAT in/VAT"], price_includes_tax=True)
    card = _card(eng, owner, "create_invoice", _invoice(("Steel Beam", 3, {"rate": "50.00"})))
    words = "Steel Beam: 50.00 is the item's own price, so VAT in is in it (13.64 on this line)."
    assert ["Tax note", words] in [[r["label"], r["value"]] for r in card["rows"]]
    assert _item_row(card) == "3 x Steel Beam @ 50.00 = 150.00 plus VAT in 13.64"  # the same figure as the sentence
    out = _approve(eng, owner, card)
    assert _said(out) == [words] and words in out["text"]


def test_a_discount_on_the_line_gives_the_tax_that_stands_on_the_invoice(books):
    eng, owner = books
    _taxes(eng, owner, "VAT", "VAT in")
    _hold(eng, owner, ["Steel Beam"], ["VAT in/VAT"], price_includes_tax=True)
    card = _card(eng, owner, "create_invoice", _invoice(("Steel Beam", 3, {"rate": "50.00"}), discount_percent="10"))
    rows = {r["label"]: r["value"] for r in card["rows"]}
    assert rows["Tax"] == "VAT in on 122.73 = 12.27"  # 135.00 after the discount, 10% of it in the price
    assert rows["Tax note"] == "Steel Beam: 50.00 is the item's own price, so VAT in is in it (12.27 on this line)."


def test_two_taxes_in_the_price_are_in_it_and_two_on_top_come_on_top_and_the_figure_is_their_sum(books):
    eng, owner = books
    _add(eng, owner, "GST", "5", True)
    _add(eng, owner, "PST", "7", True)
    _hold(eng, owner, ["Steel Beam"], ["GST", "PST"], price_includes_tax=True)
    out = _approve(eng, owner, _card(eng, owner, "create_invoice", _invoice(("Steel Beam", 2, {"rate": "50.00"}))))
    assert out["data"]["total"] == "100.00"
    assert _said(out) == ["Steel Beam: 50.00 is the item's own price, so GST and PST are in it (10.71 on this line)."]
    _add(eng, owner, "Levy", "4", False)
    _add(eng, owner, "Duty", "6", False)
    _hold(eng, owner, ["Steel Beam"], ["Levy", "Duty"])
    out = _approve(eng, owner, _card(eng, owner, "create_invoice", _invoice(("Steel Beam", 2, {"rate": "50.00"}))))
    assert _said(out) == ["Steel Beam: 50.00 is the item's own price, so Duty and Levy come on top (10.00 on this "
                          "line)."]


def test_one_tax_in_the_price_and_one_on_top_come_with_it(books):
    eng, owner = books
    _add(eng, owner, "GST", "5", True)
    _add(eng, owner, "Levy", "4", False)
    _hold(eng, owner, ["Steel Beam"], ["GST", "Levy"], price_includes_tax=True)
    out = _approve(eng, owner, _card(eng, owner, "create_invoice", _invoice(("Steel Beam", 2, {"rate": "50.00"}))))
    [words] = _said(out)
    assert words.startswith("Steel Beam: 50.00 is the item's own price, so GST and Levy come with it (")
    assert words.endswith(" on this line).")


def test_a_tax_at_zero_percent_has_no_sentence(books):
    eng, owner = books
    _taxes(eng, owner, "Zero")
    _hold(eng, owner, ["Steel Beam"], ["Zero"])
    _limit(eng, owner)
    out = _within(eng, owner, "create_invoice", _invoice(("Steel Beam", 3, {"rate": "50.00"})))
    assert out["data"]["total"] == "150.00"
    assert "own price" not in out["text"] and "tax_notes" not in out["data"]


def test_an_item_with_no_tax_keeps_its_sentence_with_the_name(books):
    eng, owner = books
    _taxes(eng, owner, "VAT")
    _hold(eng, owner, ["Steel Beam"], [])
    _hold(eng, owner, None, ["VAT"])
    out = _approve(eng, owner, _card(eng, owner, "create_invoice", _invoice(("Steel Beam", 3, {"rate": "50.00"}))))
    assert _said(out) == ["Steel Beam: 50.00 is the item's own price, and it holds no tax."]


def test_a_draft_submitted_after_the_rate_changed_keeps_no_sentence_with_a_figure_that_is_not_on_the_invoice(books):
    eng, owner = books
    _taxes(eng, owner, "VAT", "VAT in")
    _hold(eng, owner, ["Steel Beam"], ["VAT in/VAT"], price_includes_tax=True)
    number = _draft(eng, owner, ("Steel Beam", 3, {"rate": "50.00"}))
    with eng.begin() as conn:  # the rate of the day was corrected in the books after the draft was made: 20%
        conn.execute(update(tax_rate).where(tax_rate.c.name.in_(["VAT in", "VAT"])).values(rate="20"))
    card = _card(eng, owner, "submit_invoice", {"invoice": number})
    assert ["Tax", "VAT in on 136.36 = 13.64"] in [[r["label"], r["value"]] for r in card["rows"]]  # what posts
    assert not any("own price" in w for w in _warnings(card))
    assert not any("own price" in r["value"] for r in card["rows"])
    out = _approve(eng, owner, card)
    assert out["data"]["total"] == "150.00"
    assert "own price" not in out["text"] and "tax_notes" not in out["data"]


def test_a_draft_submitted_with_the_same_rate_keeps_the_sentence_with_the_tax_of_the_line(books):
    eng, owner = books
    _taxes(eng, owner, "VAT", "VAT in")
    _hold(eng, owner, ["Steel Beam"], ["VAT in/VAT"], price_includes_tax=True)
    number = _draft(eng, owner, ("Steel Beam", 3, {"rate": "50.00"}))
    out = _approve(eng, owner, _card(eng, owner, "submit_invoice", {"invoice": number}))
    assert _said(out) == ["Steel Beam: 50.00 is the item's own price, so VAT in is in it (13.64 on this line)."]
