"""The one comparison of two texts for the same name.

Case and runs of whitespace do not count; anything else does. No books:
a pure comparison.
"""
from __future__ import annotations

from erpclaw_core.text import same_text


def test_case_does_not_count():
    assert same_text("Acme Corp", "acme corp")
    assert same_text("ACME CORP", "Acme Corp")


def test_runs_of_whitespace_count_as_one_space():
    assert same_text("Acme  Corp", "Acme Corp")
    assert same_text("Acme\tCorp", "Acme Corp")
    assert same_text("Acme\n Corp", "Acme Corp")
    assert same_text("  Acme   Corp  ", "acme corp")


def test_empty_text():
    assert same_text("", "")
    assert same_text("   ", "")
    assert same_text("", "\t\n ")
    assert not same_text("", "Acme")
    assert not same_text("Acme", "")


def test_different_texts_stay_different():
    assert not same_text("Acme", "Acme Ltd")
    assert not same_text("Acme Corp", "Acme Corps")
    assert not same_text("ab", "a b")
    assert not same_text("INV-001", "INV 001")
    assert not same_text("INV-001", "INV001")


def test_unicode_forms_meet():
    assert same_text("Straße", "STRASSE")
    assert same_text("caf\u00e9", "cafe\u0301")
    assert same_text("Ａｃｍｅ", "acme")
