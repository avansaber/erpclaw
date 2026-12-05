"""An open or picked list cancels by card and frees what it held; a cancelled list does not cancel twice, and a done
list never reopens or cancels. A pick list moves no stock and posts nothing, cancelled or not.
"""
from __future__ import annotations

from pick_books import approved, fresh, ledger_lines, lines, mark_done, order, pick, read, refused

def test_a_cancelled_list_does_not_cancel_twice(engine):
    b = fresh(engine)
    pick(b, order(b, "Acme Corporation", ("Widget", "30")))
    before = ledger_lines(b)
    shown, out = approved(b, "cancel_pick_list", pick="pk-2026-00001")
    assert lines(shown, "Pick list", "Status") == [
        ["Pick list", "PK-2026-00001 for sales order SO-2026-00001 in Main Warehouse"],
        ["Status", "open → cancelled"]]
    assert shown.card["books"] == ["Nothing posts to the books: cancelling frees what the list held for other "
                                   "picks."]
    assert out.data == {"number": "PK-2026-00001"}
    assert refused(b, "cancel_pick_list", {"pick": "PK-2026-00001"}).code == "pick_already_cancelled"
    assert read(b, "get_pick_list", pick="PK-2026-00001").data["status"] == "cancelled"
    assert ledger_lines(b) == before
    # the order is free to pick again
    _, out = pick(b, "SO-2026-00001")
    assert out.data == {"number": "PK-2026-00002"}

def test_a_done_list_never_cancels(engine):
    b = fresh(engine)
    pick(b, order(b, "Acme Corporation", ("Widget", "30")))
    mark_done(b, "PK-2026-00001")
    done = refused(b, "cancel_pick_list", {"pick": "PK-2026-00001"})
    assert done.code == "pick_already_done" and "PK-2026-00001" in done.args[0]
    assert read(b, "get_pick_list", pick="PK-2026-00001").data["status"] == "done"

def test_an_unknown_list_is_refused(engine):
    b = fresh(engine)
    assert refused(b, "cancel_pick_list", {"pick": "PK-2026-00007"}).code == "pick_unknown"
