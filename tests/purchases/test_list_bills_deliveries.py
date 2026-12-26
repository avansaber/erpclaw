"""The list of open bills ends with one line for the deliveries that are owed and that no bill has taken."""
from __future__ import annotations

from erpclaw_core import door
from test_cancel_takeover import _add_tax, _company, _receive, _record_taxed_takeover, _setup


def test_the_list_of_open_bills_counts_the_deliveries_without_a_bill(engine):
    owner = door.person(engine)
    cid = _company(engine)
    _setup(engine, cid)
    _add_tax(engine, owner)
    _receive(engine, owner, quantity="10", rate="10.00")
    _receive(engine, owner, quantity="56", rate="10.00")
    taken = _receive(engine, owner, quantity="92", rate="10.00")
    _record_taxed_takeover(engine, owner, taken)
    out = door.act(engine, "list_bills", {}, owner)
    assert out["kind"] == "read", out
    last = out["text"].splitlines()[-1]
    assert last == "and 2 deliveries without a bill, 660.00 USD", out["text"]
    assert out["data"]["deliveries_without_a_bill"] == 2
    assert out["amounts"][-1]["value"] == "660.00" and out["amounts"][-1]["what"] == "outstanding"
    paid = door.act(engine, "list_bills", {"status": "paid"}, owner)
    assert "without a bill" not in paid["text"]
