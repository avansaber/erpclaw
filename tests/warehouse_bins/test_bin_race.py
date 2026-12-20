"""Two cards for one bin: approval locks the rows a card read and makes its figures again, so a bin is never
overdrawn and a card whose figures moved is shown again or refused, never saved as it was shown."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from erpclaw_core import approvals

from bin_books import amounts, approved, card, figures, fresh, read
import pytest

MOVE = {"warehouse": "Main Warehouse", "item": "Widget", "to_bin": "A-01"}


def _bins(b) -> list[tuple[str, str, str]]:
    return [a for a in amounts(read(b, "get_bin_stock", item="Widget")) if a[0] == "bin_qty"]


def test_the_second_card_for_more_than_is_left_is_refused(engine):
    b = fresh(engine)
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    first, second = card(b, "move_between_bins", quantity="60", **MOVE), card(b, "move_between_bins",
                                                                                quantity="60", **MOVE)
    assert approvals.approve(b.engine, first.approval_id, first.digest).status == "committed"
    out = approvals.approve(b.engine, second.approval_id, second.digest)
    assert out.status == "superseded"
    assert out.data["code"] == "bin_short"
    assert _bins(b) == [("bin_qty", "Main Warehouse | A-01 | Widget", "60"),
                        ("bin_qty", "Main Warehouse | unassigned | Widget", "40")]


def test_the_second_card_whose_figures_moved_is_shown_again(engine):
    b = fresh(engine)
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    first, second = card(b, "move_between_bins", quantity="30", **MOVE), card(b, "move_between_bins",
                                                                                quantity="30", **MOVE)
    assert approvals.approve(b.engine, first.approval_id, first.digest).status == "committed"
    fresh_card = approvals.approve(b.engine, second.approval_id, second.digest)
    assert fresh_card.status == "superseded" and fresh_card.card is not None
    assert figures(fresh_card)["From unassigned"] == ["40"] and figures(fresh_card)["To A-01"] == ["60"]
    done = approvals.approve(b.engine, fresh_card.approval_id, fresh_card.digest)
    assert done.status == "committed", (done.status, done.text)
    assert _bins(b) == [("bin_qty", "Main Warehouse | A-01 | Widget", "60"),
                        ("bin_qty", "Main Warehouse | unassigned | Widget", "40")]


@pytest.mark.postgres_only("row locks")
def test_two_approvals_at_once_move_the_stock_once(engine):
    b = fresh(engine)
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-02")
    cards = [card(b, "move_between_bins", quantity="70", warehouse="Main Warehouse", item="Widget", to_bin=code)
             for code in ("A-01", "A-02")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outs = list(pool.map(lambda c: approvals.approve(b.engine, c.approval_id, c.digest), cards))
    assert sorted(o.status for o in outs) == ["committed", "superseded"]
    assert [o.data.get("code") for o in outs if o.status == "superseded"] == ["bin_short"]
    held = dict((of, qty) for _, of, qty in _bins(b))
    assert held["Main Warehouse | unassigned | Widget"] == "30"
    assert sorted(held.values()) == ["30", "70"]


def test_a_bin_made_inactive_after_a_move_into_it_was_shown_is_not_filled(engine):
    b = fresh(engine)
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    move = card(b, "move_between_bins", quantity="10", **MOVE)
    approved(b, "rename_bin", warehouse="Main Warehouse", bin="A-01", active=False)
    out = approvals.approve(b.engine, move.approval_id, move.digest)
    assert out.status == "superseded"
    assert out.data["code"] == "bin_inactive"
    assert _bins(b) == [("bin_qty", "Main Warehouse | unassigned | Widget", "100")]


def test_a_bin_filled_after_its_close_was_shown_is_not_made_inactive(engine):
    b = fresh(engine)
    approved(b, "add_bin", warehouse="Main Warehouse", code="A-01")
    close = card(b, "rename_bin", warehouse="Main Warehouse", bin="A-01", active=False)
    approved(b, "move_between_bins", quantity="10", **MOVE)
    out = approvals.approve(b.engine, close.approval_id, close.digest)
    assert out.status == "superseded"
    assert out.data["code"] == "bin_holds_stock"
