"""A blank tax name on a counter sale line or among a till's default taxes is refused, never dropped, so that it is
not read as no tax. A sale line that names no tax takes the till's default taxes, and an empty list names none.

The books are the counter's, with a Sales Tax of 8 and a posting limit of 500.00.
"""
import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals, door, models
from erpclaw_pos import tables as pos
from erpclaw_pos.contracts import sale as sale_module
from erpclaw_pos.contracts import till as till_module
from erpclaw_sales import tables as sales
from tests.pos.scenarios import Counter, TILL

BLANK = "A tax name is blank. Name the tax, or leave it out."
ENDED = "Something changed since that card was made, so nothing was saved: "
BLANKS = [[""], ["   "], ["\t"], ["Sales Tax", ""], [" ", "Sales Tax"]]
IDS = ["empty", "spaces", "tab", "beside-a-name", "before-a-name"]


def counts(engine) -> list[int]:
    with engine.connect() as conn:
        return [conn.scalar(select(func.count()).select_from(table))
                for table in (pos.sale, pos.tender, models.posting, sales.invoice, sales.payment)]


def limit(counter):
    counter.play("set_policy_limit", amount="500.00")


def refused(counter, field, tool, **fields):
    out = counter.act(tool, **fields)
    assert (out["kind"], out.get("code"), out.get("field")) == ("refusal", "invalid_field", field), out
    assert out["text"] == BLANK


def waiting_from_an_older_build(monkeypatch, module, make):
    """The card of an older build: its app files differ, and it did not yet refuse a blank tax name."""
    with monkeypatch.context() as earlier:
        earlier.setattr(approvals, "impl_version", lambda contract: "older")
        earlier.setattr(module, "refuse_blank_tax", lambda *args: None)
        return make()


def ended(counter, card):
    out = door.approve(counter.engine, card["card_id"], card["digest"], counter.owner)
    assert (out["kind"], out.get("code")) == ("refusal", "invalid_field"), out
    assert out["text"] == ENDED + BLANK


def line(**more):
    return dict(item="Gift Wrap", quantity="10", **more)


def rows(card):
    assert card["kind"] == "card", card
    return {row["label"]: row["value"] for row in card["rows"]}


def stored_defaults(counter):
    return [till["default_taxes"] for till in counter.read("list_tills")["tills"]]


# ---------------------------------------------------------------- a sale line

@pytest.mark.parametrize("names", BLANKS, ids=IDS)
def test_a_blank_tax_name_on_a_counter_sale_line_is_refused(engine, names):
    c = Counter(engine).start()
    limit(c)
    before = counts(engine)

    refused(c, "lines.1.taxes", "record_counter_sale", till="Front", cash_tendered="50.00",
            lines=[line(), line(taxes=names)])
    assert counts(engine) == before


@pytest.mark.parametrize("more, total", [({}, "21.60"), ({"taxes": None}, "21.60"), ({"taxes": []}, "20.00")],
                         ids=["left-out", "null", "empty-list"])
def test_a_sale_line_that_names_no_tax_keeps_its_meaning(engine, more, total):
    c = Counter(engine).start()
    limit(c)

    out = c.sale(lines=[line(**more)])
    assert out["kind"] == "posted", out
    assert out["data"]["total"] == total


# ---------------------------------------------------------------- a till's default taxes

@pytest.mark.parametrize("names", BLANKS, ids=IDS)
def test_a_blank_default_tax_on_a_new_till_is_refused(engine, names):
    c = Counter(engine).start(setup=False, opened=False)
    limit(c)

    refused(c, "default_taxes", "set_up_till", **(TILL | {"default_taxes": names}))
    assert c.read("list_tills")["tills"] == []


def test_a_blank_default_tax_in_a_change_to_a_till_is_refused(engine):
    c = Counter(engine).start(opened=False)
    limit(c)

    refused(c, "default_taxes", "change_till", **(TILL | {"default_taxes": [""]}))
    assert stored_defaults(c) == [["Sales Tax"]]


@pytest.mark.parametrize("more", [{}, {"default_taxes": []}], ids=["left-out", "empty-list"])
def test_the_card_of_a_new_till_says_that_it_has_no_default_taxes(engine, more):
    c = Counter(engine).start(setup=False, opened=False)
    fields = {key: value for key, value in TILL.items() if key != "default_taxes"}

    assert rows(c.act("set_up_till", **fields, **more))["Default taxes"] == "none"


def test_the_card_of_a_new_till_names_its_default_taxes(engine):
    c = Counter(engine).start(setup=False, opened=False)

    assert rows(c.act("set_up_till", **TILL))["Default taxes"] == "Sales Tax"


# ---------------------------------------------------------------- what already waits

def test_a_waiting_sale_card_with_a_blank_tax_name_ends_with_the_refusal(engine, monkeypatch):
    c = Counter(engine).start()
    card = waiting_from_an_older_build(monkeypatch, sale_module, lambda: c.sale(lines=[line(taxes=[""])]))
    before = counts(engine)

    ended(c, card)
    assert counts(engine) == before
    assert c.approve(c.sale(lines=[line(taxes=["Sales Tax"])]))["data"]["total"] == "21.60"


def test_a_waiting_till_card_with_a_blank_tax_name_ends_with_the_refusal(engine, monkeypatch):
    c = Counter(engine).start(setup=False, opened=False)
    card = waiting_from_an_older_build(
        monkeypatch, till_module, lambda: c.act("set_up_till", **(TILL | {"default_taxes": ["Sales Tax", ""]})))

    ended(c, card)
    assert c.read("list_tills")["tills"] == []
    c.play("set_up_till", **TILL)
    assert stored_defaults(c) == [["Sales Tax"]]
