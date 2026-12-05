"""Pattern shapes a bank rule takes, without any books."""
from __future__ import annotations

import pytest

from erpclaw_bank.bank_rules import check_text, is_unsafe_pattern
from erpclaw_core.common import Refusal


def test_two_hundred_characters_pass_and_two_hundred_one_refuse():
    ok = "x" * 200
    assert check_text("contains", ok) == ok
    assert check_text("regex", ok) == ok
    too_long = "x" * 201
    with pytest.raises(Refusal) as caught:
        check_text("contains", too_long)
    assert caught.value.code == "rule_pattern_too_long"
    assert "200" in caught.value.message
    with pytest.raises(Refusal) as caught:
        check_text("regex", too_long)
    assert caught.value.code == "rule_pattern_too_long"
    assert "200" in caught.value.message


def test_empty_means_no_test():
    assert check_text("contains", None) is None
    assert check_text("contains", "") is None
    assert check_text("contains", "   ") is None
    assert check_text("regex", None) is None


def test_bad_pattern_refuses():
    with pytest.raises(Refusal) as caught:
        check_text("regex", "(unclosed")
    assert caught.value.code == "rule_pattern_bad"
    with pytest.raises(Refusal) as caught:
        check_text("regex", "[z-a]")
    assert caught.value.code == "rule_pattern_bad"


def test_unsafe_shapes_refuse():
    for pattern in ("(a+)+", "(ab)*", "\\1", ".*.*.*x"):
        assert is_unsafe_pattern(pattern), pattern
        with pytest.raises(Refusal) as caught:
            check_text("regex", pattern)
        assert caught.value.code == "rule_pattern_unsafe", pattern


def test_plain_shapes_pass():
    assert not is_unsafe_pattern("^ATM")
    assert not is_unsafe_pattern("fee")
    assert not is_unsafe_pattern("Monthly fee")
    assert not is_unsafe_pattern(".*fee")
    assert not is_unsafe_pattern("a+b")
    assert check_text("regex", "^ATM") == "^ATM"
    assert check_text("contains", "fee") == "fee"
    assert check_text("not_contains", "fee") == "fee"


def test_escaped_and_grouped_signs_stay_safe():
    assert not is_unsafe_pattern(r"\*literal\*")
    assert not is_unsafe_pattern("[*+]+")
    assert not is_unsafe_pattern("(ab)")
    assert not is_unsafe_pattern("a{1,2}b{2,3}")
    assert is_unsafe_pattern("a{1,}b{2,}c{3,}")
    assert not is_unsafe_pattern("a{1,}b{2,}")
