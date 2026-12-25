"""A counter sale line takes the tax of its item. A line whose item holds none takes the till's tax, and the answer
says so. "No tax" at the till is the person's word: told, not asked. The card of a sale says a tax at 0%, and the
words for the owner stay off the receipt.

The books are the counter's, with a Sales Tax of 8% on top, a Zero tax of 0%, Gift Wrap at 2.00 and a posting limit of
500.00 (none where a test says it wants the card).
"""
from erpclaw_core import door
from erpclaw_core.common import company_ctx
from erpclaw_core.documents.registry import resolve
from tests.pos.scenarios import Counter, TILL

LINE = dict(item="Gift Wrap", quantity="10")


def rows(card):
    assert card["kind"] == "card", card
    return [(row["label"], row["value"]) for row in card["rows"]]


def counter(engine, *, limit=True, taxes=None):
    c = Counter(engine).start(setup=False, opened=False)
    c.play("add_tax_rate", name="Zero", kind="sale", rate="0")
    c.play("set_up_till", **(TILL | ({} if taxes is None else {"default_taxes": taxes})))
    c.session = c.play("open_till_session", till="Front", float_counted="100.00")["number"]
    if limit:
        c.play("set_policy_limit", amount="500.00")
    return c


def test_an_item_with_no_tax_takes_the_tills_tax_and_the_answer_names_it(engine):
    c = counter(engine)

    out = c.sale(lines=[LINE], cash_tendered="50.00")  # within the limit: no card
    assert out["kind"] == "posted", out
    assert out["data"]["total"] == "21.60"
    assert "Gift Wrap has no tax of its own, so it took the till's Sales Tax." in out["text"]
    assert out["data"]["tax_notes"] == ["Gift Wrap has no tax of its own, so it took the till's Sales Tax."]
    assert out["data"]["lines"][0]["taxes"] == ["Sales Tax"]


def test_the_tax_of_an_item_wins_over_the_tills_and_a_tax_at_zero_percent_is_on_the_card(engine):
    c = counter(engine, limit=False)
    c.play("set_item_tax", items=["Gift Wrap"], taxes=[{"tax": "Zero"}])

    card = c.sale(lines=[LINE], cash_tendered="50.00")
    assert ("Tax", "Zero on 20.00 = 0.00") in rows(card)
    assert ("Tax source", "Zero, from the item: Gift Wrap") in rows(card)
    posted = c.approve(card)
    assert posted["data"]["total"] == "20.00"
    assert "Sales Tax" not in posted["text"]
    with engine.connect() as conn:  # the receipt prints the tax rows of the customer, and none of the words
        receipt = resolve(company_ctx(conn), posted["data"]["number"]).model_dump_json()
    assert "Zero on 20.00 = 0.00" in receipt
    assert "from the item" not in receipt


def test_no_tax_at_the_till_is_told_in_the_answer_and_does_not_ask(engine):
    c = counter(engine)
    c.play("set_item_tax", items=["Gift Wrap"], taxes=[{"tax": "Sales Tax"}])

    out = c.sale(lines=[dict(LINE, taxes=[])], cash_tendered="50.00")
    assert out["kind"] == "posted", out
    assert out["data"]["total"] == "20.00"
    assert "No tax on Gift Wrap, as named. It holds Sales Tax." in out["text"]


def test_a_sale_that_names_nothing_for_an_item_that_holds_a_tax_takes_the_item_tax(engine):
    c = counter(engine, taxes=[])  # the till holds no tax of its own
    c.play("set_item_tax", items=["Gift Wrap"], taxes=[{"tax": "Sales Tax"}])

    out = c.sale(lines=[LINE], cash_tendered="50.00")
    assert out["kind"] == "posted", out
    assert out["data"]["total"] == "21.60"
    assert "tax_notes" not in out["data"]


def test_a_till_without_a_tax_and_an_item_without_one_says_so_on_the_card(engine):
    c = counter(engine, limit=False, taxes=[])

    card = c.sale(lines=[LINE], cash_tendered="50.00")
    assert ("No tax", "No tax on any line.") in rows(card)
    assert ("Tax note", "Gift Wrap has no tax of its own, and the till has none.") in rows(card)
    assert c.approve(card)["data"]["total"] == "20.00"


def test_an_item_whose_tax_has_no_form_for_this_till_is_refused_with_the_way_out(engine):
    c = Counter(engine).start(setup=False, opened=False)
    c.play("add_tax_rate", name="Included Tax", kind="sale", rate="10", price_included=True)
    c.play("set_up_till", **(TILL | {"default_taxes": ["Included Tax"]}))
    c.session = c.play("open_till_session", till="Front", float_counted="100.00")["number"]
    c.play("set_item_tax", items=["Gift Wrap"], taxes=[{"tax": "Sales Tax"}])

    out = door.act(engine, "record_counter_sale", dict(till="Front", cash_tendered="50.00", lines=[LINE]), c.owner)
    assert (out["kind"], out["code"]) == ("refusal", "item_tax_form")
    assert out["text"] == ("Gift Wrap holds Sales Tax (on top), and this till has prices with the tax in them. "
                           "Name the other form with set_item_tax.")
