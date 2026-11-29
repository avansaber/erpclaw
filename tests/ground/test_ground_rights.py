"""The ground rights: the two new undo names need reverse, closing a year needs close_period."""
from __future__ import annotations

from erpclaw_core import principals as pr


def test_write_off_and_tax_reversal_need_reverse_and_close_year_needs_close_period():
    assert pr.rights_to_approve("write_off_invoice") == ("approve", "post", "reverse")
    assert pr.rights_to_approve("reverse_tax_payment") == ("approve", "post", "reverse")
    assert pr.rights_to_approve("close_year") == ("approve", "post", "close_period")
