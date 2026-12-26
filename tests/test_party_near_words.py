"""A supplier is called near an old one only when the names are alike, not when one word is the same."""
import pytest

from erpclaw_core import approvals, masters
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY


def propose(engine, **args):
    return approvals.propose(engine, REGISTRY.contracts["add_supplier"], args, ownership_check=lambda _: True)


@pytest.fixture
def paper(engine):
    with engine.begin() as conn:
        masters.create_party(company_ctx(conn), "supplier", "Northwind Paper Supply", "paper@northwind.example", "Leeds")


def test_one_word_in_common_gives_no_warning(engine, paper):
    card = propose(engine, name="Northwind Cleaning Services")
    assert card.status == "card"
    assert not any("already a supplier" in w for w in card.card.get("warnings", []))


def test_two_words_in_common_and_one_other_give_no_warning(engine, paper):
    card = propose(engine, name="Northwind Paper Company Rentals")
    assert not any("already a supplier" in w for w in card.card.get("warnings", []))


def test_every_word_of_the_old_name_in_the_new_one_still_warns(engine, paper):
    card = propose(engine, name="Northwind Paper Supply Rentals")
    assert any("Northwind Paper Supply is already a supplier" in w for w in card.card["warnings"])


def test_a_name_almost_the_same_still_warns(engine, paper):
    card = propose(engine, name="Northwind Paper Suply")
    assert any("Northwind Paper Supply is already a supplier" in w for w in card.card["warnings"])


def _warns(card, word):
    return any(f"is already a {word}" in w for w in card.card.get("warnings", []))


def test_a_customer_with_one_word_in_common_gives_no_warning(engine):
    with engine.begin() as conn:
        masters.create_party(company_ctx(conn), "customer", "Harbour Timber Yard", "yard@harbour.example", "Hull")
    card = approvals.propose(engine, REGISTRY.contracts["add_customer"], {"name": "Harbour Glass Studio"},
                             ownership_check=lambda _: True)
    assert card.status == "card"
    assert not _warns(card, "customer")
    card = approvals.propose(engine, REGISTRY.contracts["add_customer"], {"name": "Harbour Timber Yard Rentals"},
                             ownership_check=lambda _: True)
    assert _warns(card, "customer")


@pytest.mark.parametrize("kind", ["supplier", "customer"])
def test_a_rename_to_a_name_with_one_word_in_common_gives_no_warning(engine, kind):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        masters.create_party(ctx, kind, "Harbour Timber Yard", "yard@harbour.example", "Hull")
        masters.create_party(ctx, kind, "Riverside Fittings", "fit@riverside.example", "Leeds")

    def rename(name):
        return approvals.propose(engine, REGISTRY.contracts["change_" + kind], {kind: "Riverside Fittings", "name": name},
                                 ownership_check=lambda _: True)

    assert not _warns(rename("Harbour Glass Studio"), kind)
    assert _warns(rename("Harbour Timber Yard Rentals"), kind)
