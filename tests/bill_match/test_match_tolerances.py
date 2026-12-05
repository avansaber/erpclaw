"""The match tolerance card: its rows, figures, stored row and refusals.

Played through the contract's own preview and commit on fresh made-up
books, and once through the card path for the operation-key read back.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core.common import Refusal
from erpclaw_core.contracts import moves_money
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_purchases import match_settings
from erpclaw_purchases import order_tables as ot

from match_cover_setup import card_rows, context, preview_tolerances, set_tolerances


def _stored(ctx):
    return dict(ctx.conn.execute(select(ot.purchase_match_settings).where(
        ot.purchase_match_settings.c.company_id == ctx.company_id)).mappings().one())


def test_first_card_sets_one_percent_and_keeps_the_defaults(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        card = preview_tolerances(ctx, {"quantity_percent": "50"}).card
        assert card.title == "Set match tolerances"
        rows = card_rows(card)
        assert rows == {"Quantity tolerance": "0% → 50%", "Price tolerance": "0% → 0%",
                        "Bill needs order": "no → no", "Bill needs receipt": "yes → yes"}
        assert card.books == ["Nothing is posted."]
        assert card.amounts == []
        assert card.warnings == ["Bills may now be above the order by up to 50%."]
        out = set_tolerances(ctx, {"quantity_percent": "50"})
        assert out.data == {"quantity_percent": "50", "price_percent": "0",
                            "bill_needs_order": False, "bill_needs_receipt": True}
        assert out.amounts == []
        row = _stored(ctx)
        assert (row["quantity_percent"], row["price_percent"]) == ("50", "0")
        assert (row["bill_needs_order"], row["bill_needs_receipt"]) == (False, True)


def test_price_widening_to_twenty_warns_nothing(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        card = preview_tolerances(ctx, {"price_percent": "20"}).card
        assert card_rows(card)["Price tolerance"] == "0% → 20%"
        assert card.warnings == []
        out = set_tolerances(ctx, {"price_percent": "20"})
        assert out.data == {"quantity_percent": "0", "price_percent": "20",
                            "bill_needs_order": False, "bill_needs_receipt": True}


def test_price_widening_to_ten(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        out = set_tolerances(ctx, {"price_percent": "10"})
        assert out.data == {"quantity_percent": "0", "price_percent": "10",
                            "bill_needs_order": False, "bill_needs_receipt": True}


def test_second_card_changes_one_field_and_keeps_the_rest(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        set_tolerances(ctx, {"quantity_percent": "50"})
        card = preview_tolerances(ctx, {"price_percent": "10",
                                        "bill_needs_order": True}).card
        rows = card_rows(card)
        assert rows["Quantity tolerance"] == "50% → 50%"
        assert rows["Price tolerance"] == "0% → 10%"
        assert rows["Bill needs order"] == "no → yes"
        assert rows["Bill needs receipt"] == "yes → yes"
        assert card.warnings == []
        out = set_tolerances(ctx, {"price_percent": "10", "bill_needs_order": True})
        assert out.data == {"quantity_percent": "50", "price_percent": "10",
                            "bill_needs_order": True, "bill_needs_receipt": True}


def test_flag_change_alone(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        out = set_tolerances(ctx, {"bill_needs_receipt": False})
        assert out.data == {"quantity_percent": "0", "price_percent": "0",
                            "bill_needs_order": False, "bill_needs_receipt": False}


def test_nothing_sent_is_refused(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as exc:
            preview_tolerances(ctx, {})
        assert exc.value.code == "nothing_to_change"


def test_unchanged_values_are_refused(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        set_tolerances(ctx, {"quantity_percent": "50"})
        with pytest.raises(Refusal) as exc:
            preview_tolerances(ctx, {"quantity_percent": "50.00"})
        assert exc.value.code == "nothing_to_change"
        with pytest.raises(Refusal) as exc:
            set_tolerances(ctx, {"quantity_percent": "50"})
        assert exc.value.code == "nothing_to_change"


@pytest.mark.parametrize("bad", ["-1", "1000.01", "1.234", "-0.01", "1000.001"])
def test_bad_percent_is_refused(engine, bad):
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as exc:
            preview_tolerances(ctx, {"quantity_percent": bad})
        assert exc.value.code == "bad_percent"


@pytest.mark.parametrize("bad", ["words", "1,000", "50%"])
def test_misshapen_percent_is_an_invalid_field(engine, bad):
    from pydantic import ValidationError

    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(ValidationError) as exc:
            preview_tolerances(ctx, {"quantity_percent": bad})
        assert exc.value.errors()[0]["loc"] == ("quantity_percent",)


def test_percent_bounds_and_spellings(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        out = set_tolerances(ctx, {"quantity_percent": "1000", "price_percent": "0.5"})
        assert (out.data["quantity_percent"], out.data["price_percent"]) == ("1000", "0.5")


def test_warning_fires_only_when_a_percent_rises_past_twenty(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        set_tolerances(ctx, {"quantity_percent": "50", "price_percent": "30"})
        assert preview_tolerances(ctx, {"quantity_percent": "10"}).card.warnings == []
        assert preview_tolerances(ctx, {"quantity_percent": "60"}).card.warnings == [
            "Bills may now be above the order by up to 60%."]
        assert preview_tolerances(
            ctx, {"quantity_percent": "60", "price_percent": "35"}).card.warnings == [
            "Bills may now be above the order by up to 60%.",
            "Bills may now be above the order by up to 35%."]


def test_card_path_commits_and_reads_back_by_operation_key(engine):
    load_plugins()
    contract = REGISTRY.contracts["set_match_tolerances"]
    assert moves_money(contract) is False
    assert contract.amounts == ()
    card = approvals.propose(engine, contract, {"quantity_percent": "50"})
    assert card.status == "card", card.text
    assert card.card["title"] == "Set match tolerances"
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert out.data == {"quantity_percent": "50", "price_percent": "0",
                        "bill_needs_order": False, "bill_needs_receipt": True}
    with engine.connect() as conn:
        ctx = context(conn)
        back = contract.find_by_operation_key(ctx, card.operation_key)
        assert back is not None and back.data == out.data
        assert back.text == out.text
        assert contract.find_by_operation_key(ctx, "no-such-key") is None
        rows = contract.read_set(ctx, match_settings.SetMatchTolerances.model_validate(
            {"quantity_percent": "60"}))
        assert ("purchase_match_settings", ctx.company_id) in rows
