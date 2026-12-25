"""The party of a list: a supplier that holds the words beside a similar customer is used."""
from __future__ import annotations

from erpclaw_core import masters
from erpclaw_core.common import company_ctx
from erpclaw_transactions.listing import resolve_party


def test_a_supplier_word_for_word_beats_a_similar_customer(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        masters.create_party(ctx, "customer", "Smyth Supplies")
        masters.create_party(ctx, "supplier", "Smith Supplies Ltd")
        assert resolve_party(ctx, "Smith Supplies")["name"] == "Smith Supplies Ltd"



def test_only_a_similar_name_is_the_core_question(engine):
    import pytest

    from erpclaw_core.common import Refusal
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        masters.create_party(ctx, "customer", "Harris Joinery")
        with pytest.raises(Refusal) as err:
            resolve_party(ctx, "Morris Joinery")
    assert err.value.code == "party_ambiguous"
    assert err.value.message == (
        "There is no customer or supplier called Morris Joinery. A similar name is in the books: Harris Joinery. "
        "Ask the person which one. Do not choose for them. If it is a new one, add Morris Joinery first.")
    assert err.value.options == ["Harris Joinery"]
