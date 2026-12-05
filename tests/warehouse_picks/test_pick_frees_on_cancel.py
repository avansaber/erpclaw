"""A second pick is short while the first holds the stock; after the first is cancelled it is made.

The worked example: 100 widgets on hand, two orders of 60. The first pick holds 60, so the second finds 40 free and
is refused with that figure; cancelling the first frees its 60, and the second takes them. No pick posts.
"""
from __future__ import annotations

from pick_books import amounts, approved, figures, fresh, ledger_lines, order, pick, read, refused

NOTHING = "Nothing posts to the books: picking moves no stock."


def test_a_cancelled_pick_frees_its_stock_for_the_next(engine):
    b = fresh(engine)
    lines_before = ledger_lines(b)
    acme = order(b, "Acme Corporation", ("Widget", "60"))
    hooli = order(b, "Hooli", ("Widget", "60"))
    assert (acme, hooli) == ("SO-2026-00001", "SO-2026-00002")

    shown, out = pick(b, acme)
    assert figures(shown) == {"60 x Widget": ["60"], "Free after Widget": ["40"]}
    assert shown.card["books"] == [NOTHING]
    assert shown.card["filled_in"][0]["field"] == "warehouse"
    assert shown.card["filled_in"][0]["value"] == "Main Warehouse"
    assert out.data == {"number": "PK-2026-00001"}

    short = refused(b, "make_pick_list", {"order": hooli})
    assert short.code == "pick_short"
    assert "Widget" in short.args[0] and "40" in short.args[0]

    shown, out = approved(b, "cancel_pick_list", pick="PK-2026-00001")
    assert figures(shown) == {}
    assert out.data == {"number": "PK-2026-00001"}

    shown, out = pick(b, hooli)
    assert figures(shown) == {"60 x Widget": ["60"], "Free after Widget": ["40"]}
    assert out.data == {"number": "PK-2026-00002"}
    got = read(b, "get_pick_list", pick="PK-2026-00001")
    assert got.data == {"number": "PK-2026-00001", "order": acme, "status": "cancelled",
                        "warehouse": "Main Warehouse"}
    assert amounts(got) == [("to_pick", "Widget | unassigned", "60"), ("picked", "Widget | unassigned", "0")]
    assert ledger_lines(b) == lines_before

