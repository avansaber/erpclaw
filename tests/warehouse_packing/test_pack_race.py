"""Two pack cards for one pick's picked goods: approval locks the pick and its lines and makes the card again, so
two packages never hold the same picked goods; a card the first pack left too little for is refused, and one whose
figures moved is shown again, never saved as shown. A pick delivered while its pack card waited takes no package."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from erpclaw_core import approvals

from packing_books import card, deliver, figures, fresh, lines, packages, picked
import pytest


def _card(b, number: str, qty: str, **fields):
    return card(b, "pack_pick", pick=number, lines=[{"item": "Widget", "quantity": qty}], **fields)


def test_the_second_card_for_goods_the_first_packed_is_refused(engine):
    b = fresh(engine)
    number = picked(b, "Acme Corporation", ("Widget", "30"))
    first, second = _card(b, number, "20"), _card(b, number, "20")
    assert approvals.approve(b.engine, first.approval_id, first.digest).status == "committed"
    out = approvals.approve(b.engine, second.approval_id, second.digest)
    assert out.status == "superseded" and out.data["code"] == "pack_exceeds_pick"
    assert [p["number"] for p in packages(b)] == ["PKG-2026-00001"]


def test_a_card_whose_rest_moved_is_shown_again(engine):
    b = fresh(engine)
    number = picked(b, "Acme Corporation", ("Widget", "30"))
    late = _card(b, number, "5")
    assert lines(late, "Widget") == [["Widget", "5 unit into this box; 25 picked still to pack"]]
    middle = _card(b, number, "10")
    assert approvals.approve(b.engine, middle.approval_id, middle.digest).status == "committed"
    again = approvals.approve(b.engine, late.approval_id, late.digest)
    assert again.status == "superseded" and again.card is not None
    assert figures(again) == {"Widget": ["5"]}
    assert lines(again, "Widget") == [["Widget", "5 unit into this box; 15 picked still to pack"]]
    out = approvals.approve(b.engine, again.approval_id, again.digest)
    assert out.status == "committed" and out.data == {"number": "PKG-2026-00002"}


@pytest.mark.postgres_only("row locks")
def test_two_approvals_at_once_pack_the_goods_once(engine):
    b = fresh(engine)
    number = picked(b, "Hooli", ("Widget", "30"))
    cards = [_card(b, number, "20"), _card(b, number, "20")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outs = list(pool.map(lambda c: approvals.approve(b.engine, c.approval_id, c.digest), cards))
    assert sorted(o.status for o in outs) == ["committed", "superseded"]
    assert [o.data.get("code") for o in outs if o.status == "superseded"] == ["pack_exceeds_pick"]
    assert [[q for _, _, q in p["lines"]] for p in packages(b)] == [["20"]]


@pytest.mark.postgres_only("row locks")
def test_two_cards_for_one_barcode_on_two_picks_give_it_once(engine):
    b = fresh(engine)
    cards = [_card(b, picked(b, c, ("Widget", "10")), "10", barcode="BOX-9") for c in ("Acme Corporation", "Hooli")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outs = list(pool.map(lambda c: approvals.approve(b.engine, c.approval_id, c.digest), cards))
    assert sorted(o.status for o in outs) in (["committed", "refused"], ["committed", "superseded"])
    assert [o.data.get("code") for o in outs if o.status != "committed"] == ["barcode_exists"]
    assert [p["barcode"] for p in packages(b)] == ["BOX-9"]


def test_a_pick_delivered_while_the_pack_card_waited_takes_no_package(engine):
    b = fresh(engine)
    number = picked(b, "Initech", ("Widget", "10"))
    late = _card(b, number, "10")
    deliver(b, "SO-2026-00001", pick=number)
    out = approvals.approve(b.engine, late.approval_id, late.digest)
    assert out.status == "superseded" and out.data["code"] == "pick_already_done"
    assert packages(b) == []
