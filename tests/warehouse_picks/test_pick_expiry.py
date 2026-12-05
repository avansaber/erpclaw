"""Two lots with different expiry dates: the auto pick takes the sooner-expiry lot first, and a pick that would need
an expired lot is refused, naming it.

The worked example: 40 glass jars in lot E-1 (expiring 31 Jan 2027) and 40 in lot E-2 (30 Jun 2027). An order of 50
takes all of E-1 and 10 of E-2, leaving 30 free. Then 100 arrive in lot OLD-X, which expired on 1 Jan 2026: an order
of 130 finds 130 free, but only 30 of them outside the expired lot, so the pick is refused.
"""
from __future__ import annotations

from pick_books import amounts, figures, fresh, ledger_lines, order, pick, read, receive_goods, refused, tracked_item


def test_the_sooner_expiry_goes_first_and_an_expired_lot_is_refused(engine):
    b = fresh(engine)
    tracked_item(b, "Glass Jar", lot_tracked=True)
    receive_goods(b, "Glass Jar", "40", "5.00", lot="E-1", expiry="2027-01-31")
    receive_goods(b, "Glass Jar", "40", "5.00", lot="E-2", expiry="2027-06-30")
    initech = order(b, "Initech", ("Glass Jar", "50"))
    before = ledger_lines(b)

    shown, out = pick(b, initech)
    assert figures(shown) == {"40 x Glass Jar, lot E-1": ["40"], "10 x Glass Jar, lot E-2": ["10"],
                              "Free after Glass Jar": ["30"]}
    assert out.data == {"number": "PK-2026-00001"}
    assert ledger_lines(b) == before
    assert amounts(read(b, "get_pick_list", pick="PK-2026-00001")) == [
        ("to_pick", "Glass Jar | unassigned | lot E-1", "40"), ("picked", "Glass Jar | unassigned | lot E-1", "0"),
        ("to_pick", "Glass Jar | unassigned | lot E-2", "10"), ("picked", "Glass Jar | unassigned | lot E-2", "0")]

    receive_goods(b, "Glass Jar", "100", "5.00", lot="OLD-X", expiry="2026-01-01")
    hooli = order(b, "Hooli", ("Glass Jar", "130"))
    expired = refused(b, "make_pick_list", {"order": hooli})
    assert expired.code == "expired_lot"
    assert "OLD-X" in expired.args[0]


def test_a_pick_the_good_lots_cover_skips_the_expired_one(engine):
    b = fresh(engine)
    tracked_item(b, "Glass Jar", lot_tracked=True)
    receive_goods(b, "Glass Jar", "100", "5.00", lot="OLD-X", expiry="2026-01-01")
    receive_goods(b, "Glass Jar", "40", "5.00", lot="E-2", expiry="2027-06-30")
    shown, _ = pick(b, order(b, "Initech", ("Glass Jar", "25")))
    assert figures(shown) == {"25 x Glass Jar, lot E-2": ["25"], "Free after Glass Jar": ["115"]}


def test_a_named_expired_lot_is_refused(engine):
    b = fresh(engine)
    tracked_item(b, "Glass Jar", lot_tracked=True)
    receive_goods(b, "Glass Jar", "100", "5.00", lot="OLD-X", expiry="2026-01-01")
    number = order(b, "Initech", ("Glass Jar", "5"))
    expired = refused(b, "make_pick_list", {"order": number, "lines": [
        {"item": "Glass Jar", "quantity": "5", "lot": "old-x"}]})
    assert expired.code == "expired_lot" and "OLD-X" in expired.args[0]
