"""The answer check is on for the whole set: an answer the engine makes whose amounts stand out of the order of its
text fails the test that made it, and so does a card whose amounts do not stand in its lines; what the door and
approval make they check themselves, once; with the check off nothing is checked."""
from __future__ import annotations

import sys
from pathlib import Path

import answer_hook
import pytest
from erpclaw_core import approvals, contracts, door
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY, load_plugins

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import planted_answers  # noqa: E402

TESTS = HERE.parent

INNER_CONFTEST = f'''
import sys
sys.path.insert(0, {str(TESTS)!r})
sys.path.insert(0, {str(HERE)!r})
import answer_hook
from answer_hook import pytest_runtest_makereport, pytest_runtest_setup

answer_hook.install()
'''

INNER_TESTS = '''
import planted_answers
from planted_answers import Order


def test_read_in_order():
    planted_answers.planted_read(None, Order())


def test_read_out_of_order():
    planted_answers.planted_read(None, Order(order="out of order"))


def test_card_in_order():
    planted_answers.planted_preview(None, Order())


def test_card_wrong_amount():
    planted_answers.planted_preview(None, Order(order="wrong"))
'''


def test_an_answer_out_of_order_and_a_card_off_its_lines_fail_the_test_that_made_them(pytester, capsys):
    pytester.makeconftest(INNER_CONFTEST)
    pytester.makepyfile(test_inner=INNER_TESTS)
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "-rf")
    capsys.readouterr()
    result.assert_outcomes(passed=2, failed=2)
    out = result.stdout.str()
    assert "FAILED test_inner.py::test_read_out_of_order" in out
    assert "FAILED test_inner.py::test_card_wrong_amount" in out
    assert "answer of no contract on the stack, made in planted_answers.planted_read: answer_amounts" in out
    assert "card of no contract on the stack, made in planted_answers.planted_preview: card_amounts" in out


@pytest.fixture
def planted(monkeypatch):
    load_plugins()
    for contract in (planted_answers.READ, planted_answers.WRITE):
        monkeypatch.setitem(REGISTRY.contracts, contract.name, contract)
        monkeypatch.setitem(REGISTRY.contract_plugin, contract.name, "core")


def test_a_direct_call_is_checked_and_named_by_its_contract(planted):
    assert contracts._made_watch is answer_hook.watch
    planted_answers.READ.run(None, planted_answers.Order(order="out of order"))
    planted_answers.WRITE.preview(None, planted_answers.Order(order="wrong"))
    found = list(answer_hook.MISSES)
    answer_hook.MISSES.clear()
    assert [m.split(",")[0] for m in found] == ["answer of read planted_answer", "card of action planted_card"]
    assert "answer_amounts" in found[0] and "card_amounts" in found[1]


def test_the_door_and_approval_check_their_own_calls_once(engine, planted):
    owner = door.person(engine)
    answer = door.act(engine, "planted_answer", {"order": "out of order"}, owner)
    assert (answer["kind"], answer["code"]) == ("refusal", "answer_amounts")
    with pytest.raises(Refusal) as refused:
        approvals.propose(engine, planted_answers.WRITE, {"order": "wrong"})
    assert refused.value.code == "card_amounts"
    assert answer_hook.MISSES == []
    shown = door.act(engine, "planted_answer", {"order": "in order"}, owner)
    assert shown["kind"] == "read" and [a["value"] for a in shown["amounts"]] == ["40.00", "15.00"]


def test_with_the_check_off_nothing_is_checked(monkeypatch):
    monkeypatch.setattr(contracts, "_made_watch", None)
    planted_answers.planted_read(None, planted_answers.Order(order="out of order"))
    planted_answers.planted_preview(None, planted_answers.Order(order="wrong"))
    assert answer_hook.MISSES == []


def test_a_writes_outcome_out_of_order_is_one_miss_named_by_its_write(planted, monkeypatch):
    """Approval checks the names of a write's outcome and the engine never checks its order: the check does."""
    monkeypatch.setattr(planted_answers.WRITE, "commit", planted_answers.planted_outcome)
    planted_answers.WRITE.commit(None, planted_answers.Order(order="out of order"), "key")
    found = list(answer_hook.MISSES)
    answer_hook.MISSES.clear()
    assert len(found) == 1
    assert found[0].split(",")[0] == "answer of action planted_card"
    assert "planted_answers.planted_outcome" in found[0] and "answer_amounts" in found[0]


def test_a_write_approved_with_an_outcome_out_of_order_is_one_miss_and_its_card_is_none(engine, monkeypatch):
    load_plugins()
    contract = planted_answers.WRITE_OUT
    monkeypatch.setitem(REGISTRY.contracts, contract.name, contract)
    monkeypatch.setitem(REGISTRY.contract_plugin, contract.name, "core")
    owner = door.person(engine)
    card = door.act(engine, contract.name, {"order": "in order"}, owner)
    assert card["kind"] == "card", card
    assert answer_hook.MISSES == []  # the card of the door and of approval: checked by them, not by the check
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    found = list(answer_hook.MISSES)
    answer_hook.MISSES.clear()
    assert len(found) == 1, found
    assert found[0].split(",")[0] == "answer of action planted_outcome_card"
    assert "planted_answers.planted_outcome" in found[0] and "answer_amounts" in found[0]
