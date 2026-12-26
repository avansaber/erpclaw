"""Amount names are each contract's own declaration, held to a name rule.

A contract returns a name it declares, whatever core's own list holds; a
name it does not declare is refused; a declared name outside the rule is
refused when the contract is made. A quantity figure is the exact decimal
text with its sign, shown as typed, for cards and answers alike; a money
figure keeps its scale.
"""
import pytest

from erpclaw_core.common import Refusal
from erpclaw_core.contracts import (AMOUNT_NAME, AMOUNT_WHAT, Amount, Contract, Input, Result, Shown,
                                    check_amount_names, check_answer, check_card_amounts)
from erpclaw_core.plugins import REGISTRY, load_plugins

NEW_NAME = "settlement_total"


class _In(Input):
    pass


def _read(name, amounts):
    return Contract(name=name, plugin="core", effect="read", description="a planted read",
                    input_model=_In, run=lambda ctx, inp: Result("no figures"), amounts=amounts)


def test_declared_new_name_passes():
    assert NEW_NAME not in AMOUNT_WHAT
    contract = _read("planted_settlement", (NEW_NAME,))
    check_amount_names(contract, [Amount(NEW_NAME, None, "12.50", "USD")])


def test_returned_but_undeclared_name_is_refused():
    contract = _read("planted_settlement", ("total",))
    with pytest.raises(Refusal) as caught:
        check_amount_names(contract, [Amount(NEW_NAME, None, "12.50", "USD")])
    assert caught.value.code == "amount_name"


@pytest.mark.parametrize("name", ["Total", "9lives", "has space", "has-dash", "x" * 41, ""])
def test_name_outside_the_rule_is_refused_when_made(name):
    with pytest.raises(ValueError) as caught:
        _read("planted_settlement", (name,))
    assert repr(name) in str(caught.value)
    assert "planted_settlement" in str(caught.value)


@pytest.mark.parametrize("name", ["a", "rate", "z9_", "x" * 40])
def test_name_inside_the_rule_is_accepted_when_made(name):
    assert _read("planted_settlement", (name,)).amounts == (name,)


def test_every_first_party_contract_passes_the_rule():
    load_plugins()
    bad = [(c.name, n) for c in REGISTRY.contracts.values() for n in c.amounts if not AMOUNT_NAME.match(n)]
    assert bad == []


def test_result_and_answer_with_a_new_declared_name():
    contract = _read("planted_settlement", (NEW_NAME,))
    shown = Shown("USD")
    text = f"Settled {shown.amount('12.50', what=NEW_NAME)}."
    result = Result(text, amounts=shown.amounts)
    check_amount_names(contract, result.amounts)
    assert check_answer(contract, result) == [{"what": NEW_NAME, "of": None, "value": "12.50",
                                               "currency": "USD"}]


def test_card_with_a_quantity_figure_shows_it_as_typed():
    shown = Shown("USD")
    shown.line("On hand", f"{shown.quantity('30')} on hand")
    shown.line("Still due", f"{shown.quantity('-2')} still due")
    card = shown.card().as_dict()
    check_card_amounts(card)
    assert [(a["label"], a["kind"], a["value"]) for a in card["amounts"]] == [
        ("On hand", "quantity", "30"), ("Still due", "quantity", "-2")]


def test_answer_with_a_quantity_figure_shows_it_as_typed():
    contract = _read("planted_stock", ("on_hand", "still_due"))
    shown = Shown("USD")
    text = (f"On hand {shown.quantity('30', what='on_hand')}; "
            f"still due {shown.quantity('-2', what='still_due')}.")
    result = Result(text, amounts=shown.amounts)
    assert check_answer(contract, result) == [
        {"what": "on_hand", "of": None, "value": "30", "currency": "USD", "kind": "quantity"},
        {"what": "still_due", "of": None, "value": "-2", "currency": "USD", "kind": "quantity"}]


def test_money_figure_keeps_its_scale():
    shown = Shown("USD")
    assert shown.amount("2.5") == "2.50"
    assert shown.quantity("2.5") == "2.5"
    contract = _read("planted_priced", ("total", "count"))
    priced = Shown("USD")
    text = f"Total {priced.amount('2.5', what='total')} for {priced.quantity('2.5', what='count')}."
    result = Result(text, amounts=priced.amounts)
    assert check_answer(contract, result) == [
        {"what": "total", "of": None, "value": "2.50", "currency": "USD"},
        {"what": "count", "of": None, "value": "2.5", "currency": "USD", "kind": "quantity"}]


def test_quantity_figure_carries_no_currency():
    contract = _read("planted_stock", ("on_hand",))
    result = Result("On hand 30.", amounts=[Amount("on_hand", None, "30", "XXX", kind="quantity")])
    assert check_answer(contract, result) == [
        {"what": "on_hand", "of": None, "value": "30", "currency": "XXX", "kind": "quantity"}]


def test_quantity_figure_outside_decimal_text_is_refused():
    contract = _read("planted_stock", ("on_hand",))
    result = Result("On hand a lot.", amounts=[Amount("on_hand", None, "a lot", "USD", kind="quantity")])
    with pytest.raises(Refusal) as caught:
        check_answer(contract, result)
    assert caught.value.code == "answer_amounts"


def test_quantity_figure_needs_an_exact_number():
    with pytest.raises(ValueError):
        Shown("USD").quantity(2.5)


def test_a_card_never_holds_a_named_figure():
    """A figure with a name goes into the list of a result's amounts; on a card no string would ever hold it."""
    shown = Shown("USD")
    shown.line("Total", f"{shown.amount('12.50', what='total')} USD")
    with pytest.raises(RuntimeError, match="named figure"):
        shown.card()
    plain = Shown("USD")
    plain.line("Total", f"{plain.amount('12.50')} USD")
    assert [a.value for a in plain.card().amounts] == ["12.50"]
