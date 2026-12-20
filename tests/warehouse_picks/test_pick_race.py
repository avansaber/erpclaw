"""Two pick cards for one stock: approval locks the stock rows a card read and makes its figures again, so two lists
never hold the same free stock, and a card whose figures moved is refused or shown again, never saved as shown."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from erpclaw_core import approvals

from pick_books import approved, card, figures, fresh, order
import pytest


def test_the_second_card_for_stock_the_first_took_is_refused(engine):
    b = fresh(engine)
    first, second = (card(b, "make_pick_list", order=order(b, c, ("Widget", "60"))) for c in ("Acme Corporation",
                                                                                               "Hooli"))
    assert approvals.approve(b.engine, first.approval_id, first.digest).status == "committed"
    out = approvals.approve(b.engine, second.approval_id, second.digest)
    assert out.status == "superseded"
    assert out.data["code"] == "pick_short"


def test_a_card_whose_free_figure_moved_is_shown_again(engine):
    b = fresh(engine)
    late = card(b, "make_pick_list", order=order(b, "Acme Corporation", ("Widget", "30")))
    assert figures(late) == {"30 x Widget": ["30"], "Free after Widget": ["70"]}
    approved(b, "make_pick_list", order=order(b, "Hooli", ("Widget", "50")))
    again = approvals.approve(b.engine, late.approval_id, late.digest)
    assert again.status == "superseded" and again.card is not None
    assert figures(again) == {"30 x Widget": ["30"], "Free after Widget": ["20"]}
    assert approvals.approve(b.engine, again.approval_id, again.digest).status == "committed"


@pytest.mark.postgres_only("row locks")
def test_two_approvals_at_once_hold_the_stock_once(engine):
    b = fresh(engine)
    cards = [card(b, "make_pick_list", order=order(b, c, ("Widget", "70"))) for c in ("Acme Corporation", "Hooli")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outs = list(pool.map(lambda c: approvals.approve(b.engine, c.approval_id, c.digest), cards))
    assert sorted(o.status for o in outs) == ["committed", "superseded"]
    assert [o.data.get("code") for o in outs if o.status == "superseded"] == ["pick_short"]
