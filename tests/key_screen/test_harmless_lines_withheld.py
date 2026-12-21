"""A line with nothing secret in it is withheld whole when the end of what it names is not certain."""
from __future__ import annotations

import pytest

from erpclaw_core import credentials

# Each case: ordinary words that name a password or an authorization, then go on in a way that could hide an end.
HARMLESS = {
    "three_quotes": 'Note: password: see """ the minutes',
    "quoted_word": 'The bank says authorization: "pending" until Friday',
    "backslash": "Door password: ask at the desk \\",
}


@pytest.mark.parametrize("case", HARMLESS)
def test_a_harmless_line_whose_end_is_not_certain_is_withheld_whole(case):
    assert credentials.shown_text(HARMLESS[case], "field 1") == "Withheld (field 1)."
