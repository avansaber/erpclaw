"""Branding from books with no logo: name, profile, paper, no logo."""
from __future__ import annotations

from erpclaw_core import door
from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only
from erpclaw_core.documents import branding as branding_of


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _branding(engine):
    with read_only(engine) as conn:
        return branding_of(company_ctx(conn))


def test_fresh_books_have_name_profile_and_no_logo(engine):
    found = _branding(engine)
    assert found.company_name == "Stark Manufacturing"
    assert sorted(found.profile) == sorted(
        (
            "address_line1",
            "address_line2",
            "city",
            "postcode",
            "country",
            "email",
            "phone",
            "tax_number",
        )
    )
    assert found.paper == "A4"
    assert found.logo is None
    assert found.logo_sha256 is None
    assert found.logo_media_type is None


def test_us_profile_is_letter_elsewhere_is_a4(engine):
    owner = door.person(engine)
    _play(engine, owner, "set_company_profile", {"country": "US", "city": "Springfield"})
    found = _branding(engine)
    assert found.paper == "Letter"
    assert found.profile["country"] == "US"
    assert found.logo is None
    _play(engine, owner, "set_company_profile", {"country": "DE", "city": "Berlin"})
    found = _branding(engine)
    assert found.paper == "A4"
    assert found.profile["country"] == "DE"
    assert found.logo is None
