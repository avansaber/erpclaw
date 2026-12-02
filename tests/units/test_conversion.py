"""The conversion service, called directly: exact decimals, refusals, and the ported figures.

The money of a line never changes: the caller keeps quantity x rate in the
line's own unit; only the stock quantity converts. Expected figures are
exact fractions, rounded half up at 4 places (stock quantity) or 6 (factors
and unit costs).
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core import door
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.masters import find_item
from erpclaw_core.units import Converted, default_unit, stock_quantity, unit_cost

WEIGHT = [("Kilogram", "weight", "1"), ("Gram", "weight", "0.001"),
          ("Pound", "weight", "0.453592"), ("Ounce", "weight", "0.028350"),
          ("Carat", "weight", "0.0002"), ("Ton", "weight", "1000")]
TIME = [("Hour", "time", "1"), ("Minute", "time", "0.016667"), ("Second", "time", "0.000278")]
LENGTH = [("Meter", "length", "1"), ("Kilometer", "length", "1000"),
          ("Centimeter", "length", "0.01"), ("Millimeter", "length", "0.001"),
          ("Foot", "length", "0.3048"), ("Inch", "length", "0.0254")]


@pytest.fixture
def weighed(engine):
    owner = door.person(engine)
    for name, category, factor in WEIGHT + TIME + LENGTH:
        card = door.act(engine, "add_unit", {"name": name, "category": category, "factor": factor},
                        owner)
        assert card["kind"] == "card", card
        assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    return engine


def _convert(eng, stock_unit, quantity, unit):
    with eng.connect() as conn:
        return stock_quantity(company_ctx(conn), {"unit": stock_unit}, quantity, unit)


def test_two_boxes_on_a_line_give_two_thousand_eaches(engine):
    owner = door.person(engine)
    for action, fields in (("add_item", {"name": "Nails", "price": "45.00", "unit": "each"}),
                           ("add_unit", {"name": "box", "category": "each", "factor": "1000"})):
        card = door.act(engine, action, fields, owner)
        assert card["kind"] == "card", card
        assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        item = find_item(ctx, "Nails")
        out = stock_quantity(ctx, item, Decimal("2"), "box")
    assert out == Converted(Decimal("2000.0000"), "each", Decimal("1000.000000"))
    value = Decimal("2") * Decimal("45.00")
    assert value == Decimal("90.00")
    assert unit_cost(value, out.stock_quantity) == Decimal("0.045000")


def test_tiny_quantity_rounds_to_zero_and_is_refused(engine):
    owner = door.person(engine)
    for action, fields in (("add_item", {"name": "Nails", "price": "0.10", "unit": "each"}),
                           ("add_unit", {"name": "box", "category": "each", "factor": "2"})):
        card = door.act(engine, action, fields, owner)
        assert card["kind"] == "card", card
        assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        item = find_item(ctx, "Nails")
        with pytest.raises(Refusal) as caught:
            stock_quantity(ctx, item, Decimal("0.00001"), "box")
    assert caught.value.code == "uom_rounds_to_zero"
    assert str(caught.value) == "0.00001 box is 0 each at 4 places, so nothing would move."


def test_virtual_stock_unit_converts_as_its_own_base(engine):
    owner = door.person(engine)
    card = door.act(engine, "add_item", {"name": "Screws", "price": "5.00", "unit": "spool"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        item = find_item(ctx, "Screws")
        out = stock_quantity(ctx, item, Decimal("5"), "spool")
    assert out == Converted(Decimal("5.0000"), "spool", Decimal("1.000000"))


TRYTON_TABLE = [
    # from-unit, quantity, stock-unit, stock quantity, factor used
    ("Kilogram", "100", "Gram", "100000.0000", "1000.000000"),
    ("Gram", "1", "Pound", "0.0022", "0.002205"),
    ("Second", "5", "Minute", "0.0834", "0.016680"),
    ("Second", "25", "Hour", "0.0070", "0.000278"),
    ("Millimeter", "3", "Inch", "0.1181", "0.039370"),
    ("Gram", "2", "Gram", "2.0000", "1.000000"),
    ("Kilometer", "1", "Meter", "1000.0000", "1000.000000"),
    ("Foot", "1", "Inch", "12.0000", "12.000000"),
    ("Centimeter", "30", "Meter", "0.3000", "0.010000"),
]


@pytest.mark.parametrize("unit, qty, stock, want_qty, want_factor", TRYTON_TABLE)
def test_tryton_conversions_in_exact_decimals(weighed, unit, qty, stock, want_qty, want_factor):
    out = _convert(weighed, stock, Decimal(qty), unit)
    assert out == Converted(Decimal(want_qty), stock, Decimal(want_factor))


def test_tryton_seventh_of_an_ounce_stays_put(weighed):
    out = _convert(weighed, "Ounce", Decimal(1) / Decimal(7), "Ounce")
    assert out == Converted(Decimal("0.1429"), "Ounce", Decimal("1.000000"))


def test_tryton_across_categories_is_refused(weighed):
    with weighed.connect() as conn:
        with pytest.raises(Refusal) as caught:
            stock_quantity(company_ctx(conn), {"unit": "Pound"}, Decimal("3"), "Millimeter")
    assert caught.value.code == "unit_wrong_category"
    assert str(caught.value) == "Millimeter is a length unit. Pound is the stock unit: both must share a category."
    assert caught.value.options == ["Carat", "Gram", "Kilogram", "Ounce", "Pound", "Ton"]


def test_odoo_tons_and_erpnext_carats_in_exact_decimals(weighed):
    out = _convert(weighed, "Ton", Decimal("1020000"), "Gram")
    assert out == Converted(Decimal("1.0200"), "Ton", Decimal("0.000001"))
    assert unit_cost(Decimal("2040000"), out.stock_quantity) == Decimal("2000000.000000")
    out = _convert(weighed, "Gram", Decimal("1"), "Carat")
    assert out == Converted(Decimal("0.2000"), "Gram", Decimal("0.200000"))


def test_unknown_unit_asks_with_stock_category_choices(weighed):
    with weighed.connect() as conn:
        with pytest.raises(Refusal) as caught:
            stock_quantity(company_ctx(conn), {"unit": "Gram"}, Decimal("1"), "crate")
    assert caught.value.code == "unit_unknown"
    assert str(caught.value) == "I can't find a unit called 'crate'."
    assert caught.value.options == ["Carat", "Gram", "Kilogram", "Ounce", "Pound", "Ton"]
    assert caught.value.data["field"] == "unit"


def test_negative_quantity_converts_and_same_name_matches(weighed):
    out = _convert(weighed, "Gram", Decimal("-2"), "kilograms")
    assert out == Converted(Decimal("-2000.0000"), "Gram", Decimal("1000.000000"))


def test_unit_cost_rounds_half_up_at_six_places():
    assert unit_cost(Decimal("90.00"), Decimal("2000")) == Decimal("0.045000")
    assert unit_cost(Decimal("10"), Decimal("3")) == Decimal("3.333333")
    assert unit_cost(Decimal("1"), Decimal("6")) == Decimal("0.166667")
    with pytest.raises(ValueError):
        unit_cost(Decimal("10"), Decimal("0"))


def test_default_unit_prefers_buying_and_selling_units():
    item = {"unit": "each", "purchase_unit": "box", "sales_unit": None}
    assert default_unit(item, "buy") == "box"
    assert default_unit(item, "sell") == "each"
    assert default_unit(item, "count") == "each"
    assert default_unit({"unit": "each"}, "buy") == "each"


def test_service_arguments_must_be_exact(engine):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(ValueError):
            stock_quantity(ctx, {"unit": "unit"}, 1.5, "unit")
        with pytest.raises(ValueError):
            unit_cost(Decimal("1"), 0.5)
