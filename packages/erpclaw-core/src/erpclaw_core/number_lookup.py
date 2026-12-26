"""Find the records a typed document number names, by their numbers.

This is a lookup of a typed number among the numbers of records, not a reading of the owner's words. The order
is fixed: the number itself, then the number the record had in earlier books (its old number), then the last
digits. A step that finds records ends the search, so a number that is one record's own number never also
names another record by its old number.
"""
from __future__ import annotations

import re

_TRAILING_DIGITS = re.compile(r"(\d+)$")


def _last_digits(number: str) -> str | None:
    """The run of digits that ends a number, without its leading zeros ("A-1042" gives "1042")."""
    found = _TRAILING_DIGITS.search(number.strip())
    return found.group(1).lstrip("0") or "0" if found else None


def ends_with(number: str | None, typed: str) -> bool:
    """Whether typed digits are the last digits of a number: all of its final run of digits, leading zeros aside."""
    if not number or not (typed.isascii() and typed.isdigit()):
        return False
    return _last_digits(number) == (typed.lstrip("0") or "0")


def fitting(rows: list[dict], said: str) -> tuple[str, list[dict]]:
    """The rows the typed number names and the step that found them: "number", "old" or "digits", else "none".
    Each row has a `number` and may have an `old_number`. A number names one row; an old number may name several
    (a cancelled document frees its old number for the right one), and so may the last digits. The caller asks which
    one is meant, and may first drop the rows that no longer stand."""
    typed = said.strip().upper()
    if not typed:
        return "none", []
    own = [r for r in rows if r["number"].upper() == typed]
    if own:
        return "number", own[:1]
    earlier = [r for r in rows if (r.get("old_number") or "").strip() and r["old_number"].strip().upper() == typed]
    if earlier:
        return "old", earlier
    ending = [r for r in rows if ends_with(r["number"], typed) or ends_with(r.get("old_number"), typed)]
    if ending:
        return "digits", ending
    return "none", []
