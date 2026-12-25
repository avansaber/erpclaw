"""A service visit bill takes the tax of each part's item. Labour, which has no item, takes the normal tax of the books.
Each doubt is heard: it asks for the owner's Yes, also within a posting limit, or it stands in the answer.

The books are the demo books with a VAT of 10% on top, a Zero tax of 0%, Copper Wire at 28.00 and 50.00 of labour.
"""
from tests.maintenance.scenarios import (
    LABOUR, PART, approve, ask, equipment, propose, record_visit, save, visit_stock,
)

NO_TAX = ("Labour: no tax is set. Give all items that have no tax yet a tax, or set the normal tax of these books "
          "with set_item_tax.")


def books(engine, *, wire_holds=("VAT",), limit=True):
    """A visit with two Copper Wire and labour, under a posting limit of 500.00 (none when `limit` is false: each
    bill is then a card)."""
    number = equipment(engine)["number"]
    visit_stock(engine)
    save(engine, "add_account", number="4200", name="Consulting", parent="4000")
    save(engine, "add_tax_rate", name="VAT", kind="sale", rate="10")
    save(engine, "add_tax_rate", name="Zero", kind="sale", rate="0")
    if wire_holds:
        save(engine, "set_item_tax", items=["Copper Wire"], taxes=[{"tax": name} for name in wire_holds])
    if limit:
        save(engine, "set_policy_limit", amount="500.00")
    return record_visit(engine, number, parts=[PART])


def rows(card):
    return [(row["label"], row["value"]) for row in card["rows"]]


def test_labour_with_no_tax_in_books_that_charge_one_asks_within_the_limit(engine):
    visit = books(engine)

    card = propose(engine, "bill_service_visit", visit=visit, labour=LABOUR)
    assert "No tax on Labour (line 2). If tax is due, name it and ask for a new card." in card["warnings"]
    assert ("No tax", NO_TAX) in rows(card)
    assert ("Tax", "VAT on 56.00 = 5.60") in rows(card)
    posted = approve(engine, card)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["total"] == "111.60"


def test_a_visit_without_any_tax_asks_and_its_card_says_so(engine):
    visit = books(engine, wire_holds=())

    card = propose(engine, "bill_service_visit", visit=visit, labour=LABOUR)
    assert "This invoice adds no tax. If tax is due, name it and ask for a new card." in card["warnings"]
    assert ("No tax", "No tax on any line.") in rows(card)
    posted = approve(engine, card)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["total"] == "106.00"


def test_labour_takes_the_normal_tax_of_the_books_and_the_answer_says_so(engine):
    visit = books(engine)
    save(engine, "set_item_tax", normal_tax=True, taxes=[{"tax": "VAT"}])

    posted = ask(engine, "bill_service_visit", visit=visit, labour=LABOUR)  # within the limit: no card
    assert posted["kind"] == "posted", posted
    assert posted["data"]["total"] == "116.60"
    assert "Labour took the normal tax of the books, VAT." in posted["text"]
    assert posted["data"]["tax_notes"] == ["Labour took the normal tax of the books, VAT."]


def test_the_card_of_a_visit_carries_the_sentence_that_the_answer_will_say(engine):
    visit = books(engine, limit=False)
    save(engine, "set_item_tax", normal_tax=True, taxes=[{"tax": "VAT"}])

    card = propose(engine, "bill_service_visit", visit=visit, labour=LABOUR)
    assert ("Tax note", "Labour took the normal tax of the books, VAT.") in rows(card)
    assert ("Tax", "VAT on 106.00 = 10.60") in rows(card)
    posted = approve(engine, card)
    assert posted["data"]["total"] == "116.60"
    assert "(116.60 USD). Labour took the normal tax of the books, VAT." in posted["text"]


def test_a_tax_at_zero_percent_is_a_row_of_the_card_with_its_source(engine):
    visit = books(engine, wire_holds=("Zero",), limit=False)

    card = propose(engine, "bill_service_visit", visit=visit, labour=LABOUR | {"taxes": ["Zero"]})
    assert ("Tax", "Zero on 106.00 = 0.00") in rows(card)
    assert ("Tax source", "Zero, from the item: Copper Wire") in rows(card)
    assert ("Tax source", "Zero, as named: Labour") in rows(card)
    assert approve(engine, card)["data"]["total"] == "106.00"


def test_no_tax_is_its_own_field_and_the_yes_stays_for_a_word_that_was_only_sent(engine):
    visit = books(engine)

    card = propose(engine, "bill_service_visit", visit=visit, parts=[{"no_tax": True}],
                   labour=LABOUR | {"no_tax": True})
    assert "This invoice adds no tax. If tax is due, name it and ask for a new card." in card["warnings"]
    assert approve(engine, card)["data"]["total"] == "106.00"
