"""The country gives the two choices that follow from it: how dates are written, and the time zone. A country with
more than one clock gets a zone and a warning, never a question before the card. What the owner sends wins."""
from __future__ import annotations

from erpclaw_core import door
from test_usa_setup import _new_pending

from conftest import drop_everything


def _card(country=None, **more):
    eng, owner = _new_pending()
    try:
        card = door.act(eng, "set_up_company", {"name": "Co", "currency": "GBP", **more,
                                                **({"country": country} if country else {})}, owner)
        assert card["kind"] == "card", card
        return card
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def _filled(card):
    return {row["field"]: row for row in card["filled_in"]}


def test_gb_gives_day_first_and_london_time():
    card = _card("GB")
    assert _rows(card)["Dates"] == "Day first: 03/04 is 3 April"
    assert _rows(card)["Time zone"] == "Europe/London"
    assert _filled(card)["date_order"]["why"] == "country" and _filled(card)["time_zone"]["why"] == "country"
    assert not [w for w in card["warnings"] if "more than one time zone" in w]


def test_what_the_owner_sent_wins_over_the_country():
    card = _card("GB", date_order="MDY", time_zone="UTC")
    assert _rows(card)["Dates"] == "Month first: 03/04 is 4 March" and _rows(card)["Time zone"] == "UTC"
    assert "date_order" not in _filled(card) and "time_zone" not in _filled(card)


def test_a_country_with_more_than_one_zone_gets_a_zone_and_a_warning():
    card = _card("US", currency="USD")
    assert _rows(card)["Dates"] == "Month first: 03/04 is 4 March"
    assert [w for w in card["warnings"] if w.startswith("US has more than one time zone")]
    assert _filled(card)["time_zone"]["why"] == "country"


def test_a_country_with_many_zones_takes_the_zone_of_most_of_its_people(monkeypatch):
    from erpclaw_core import company_contracts

    monkeypatch.setattr(company_contracts, "_default_time_zone", lambda: "UTC")
    for country, currency, zone in (("AU", "AUD", "Australia/Sydney"), ("CA", "CAD", "America/Toronto"),
                                    ("BR", "BRL", "America/Sao_Paulo"), ("RU", "RUB", "Europe/Moscow")):
        card = _card(country, currency=currency)
        assert _rows(card)["Time zone"] == zone, (country, _rows(card))
        assert [w for w in card["warnings"] if w.startswith(f"{country} has more than one time zone")]
    monkeypatch.setattr(company_contracts, "_default_time_zone", lambda: "Europe/Berlin")
    assert _rows(_card("CN", currency="CNY"))["Time zone"] == "Asia/Shanghai"
