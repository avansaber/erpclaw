"""Whether two texts are the same name.

A name arrives with whatever capitalisation and spacing its source used
("ACME  Corp" on a bank line, "acme corp" in the provider's list), so
every such comparison goes through the one function here: equal without
regard to case and runs of whitespace. Compatibility forms meet (a
composed or decomposed letter, a full-width letter), and "ß" meets "SS",
by the same folding the stored text key uses; punctuation still counts,
so "INV-001" is not "INV 001".
"""
from __future__ import annotations

import unicodedata


def _key(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def same_text(a: str, b: str) -> bool:
    """Whether `a` and `b` are the same text: each in Unicode compatibility
    form, each run of whitespace as one space, surrounding space off, then
    fully case folded. Empty meets empty, and space-only meets empty."""
    return _key(a) == _key(b)
