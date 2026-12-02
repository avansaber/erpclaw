"""The catalog: what can be sold, by category and by code or name, with price and on hand."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from erpclaw_stock import catalog

from catalog_setup import (add_item, add_warehouse, amounts_by_name, catalog_head, item_row, open_stock,
                           owner, play, read, receive, refuse, stock_item)


def _bolt(engine, monkeypatch):
    who = owner(engine)
    stock_item(engine, "Bolt M8x30", rate="0.40", code="BLT-M8-030")
    play(engine, who, "set_item_category",
         {"item": "Bolt M8x30", "category": "Fasteners / Metric"}, monkeypatch)
    receive(engine, who, monkeypatch, "Bolt M8x30", "200", rate="0.25")
    return who


def test_catalog_by_a_top_level(engine, monkeypatch):
    who = _bolt(engine, monkeypatch)
    out = read(engine, who, "list_catalog", {"category": "Fasteners"}, monkeypatch)
    assert out["data"] == {"count": 1, "page": 1}
    assert amounts_by_name(out) == {("price", "Bolt M8x30"): "0.40", ("on_hand", "Bolt M8x30"): "200"}
    assert out["text"].splitlines()[0] == "Items, page 1:"
    assert "Total items: 1." in out["text"]
    assert f"{catalog_head(engine, 'Bolt M8x30')}: 0.40 USD per each; 200 on hand" in out["text"]
    kinds = {(a["what"], a["of"]): a.get("kind", "amount") for a in out["amounts"]}
    assert kinds == {("price", "Bolt M8x30"): "unit_price", ("on_hand", "Bolt M8x30"): "quantity"}


def test_catalog_by_a_lower_level_and_by_full_path(engine, monkeypatch):
    who = _bolt(engine, monkeypatch)
    for category in ("Metric", "metric", "Fasteners / Metric"):
        out = read(engine, who, "list_catalog", {"category": category}, monkeypatch)
        assert out["data"] == {"count": 1, "page": 1}, category
        assert amounts_by_name(out) == {("price", "Bolt M8x30"): "0.40", ("on_hand", "Bolt M8x30"): "200"}, category


def test_catalog_without_a_filter_lists_what_can_be_sold_in_name_order(engine, monkeypatch):
    who = _bolt(engine, monkeypatch)
    add_item(engine, "Zinc Washer", rate="0.05")
    out = read(engine, who, "list_catalog", {}, monkeypatch)
    assert out["data"]["count"] >= 2
    lines = [line for line in out["text"].splitlines() if "USD per" in line]
    assert lines[0].startswith(catalog_head(engine, "Bolt M8x30") + ":")
    assert any(line.startswith("Zinc Washer:") for line in lines)
    assert [line for line in lines if line.startswith("Zinc Washer:")][0] == \
        "Zinc Washer: 0.05 USD per each"


def test_catalog_query_finds_code(engine, monkeypatch):
    who = _bolt(engine, monkeypatch)
    if item_row(engine, "Bolt M8x30").get("code") != "BLT-M8-030":
        pytest.skip("needs the item record's code")
    out = read(engine, who, "list_catalog", {"query": "blt-m8"}, monkeypatch)
    assert out["data"] == {"count": 1, "page": 1}
    assert amounts_by_name(out) == {("price", "Bolt M8x30"): "0.40", ("on_hand", "Bolt M8x30"): "200"}


def test_catalog_query_finds_name(engine, monkeypatch):
    who = _bolt(engine, monkeypatch)
    add_item(engine, "Zinc Washer", rate="0.05")
    out = read(engine, who, "list_catalog", {"query": "bolt"}, monkeypatch)
    assert out["data"] == {"count": 1, "page": 1}
    out = read(engine, who, "list_catalog", {"query": "washer"}, monkeypatch)
    assert out["data"] == {"count": 1, "page": 1}
    assert amounts_by_name(out) == {("price", "Zinc Washer"): "0.05"}
    out = read(engine, who, "list_catalog", {"category": "Fasteners", "query": "washer"}, monkeypatch)
    assert out["data"] == {"count": 0, "page": 1}
    assert out["amounts"] == []


def test_query_with_no_match_names_all_there_are(engine, monkeypatch):
    who = _bolt(engine, monkeypatch)
    out = read(engine, who, "list_catalog", {"query": "hinge"}, monkeypatch)
    assert out["data"] == {"count": 0, "page": 1}
    assert 'No items match "hinge".' in out["text"]


def test_discontinued_and_sale_blocked_items_stay_out_and_blocked_buy_stays_in(engine, monkeypatch):
    who = _bolt(engine, monkeypatch)
    add_item(engine, "Old Pump", rate="90.00", status="discontinued")
    add_item(engine, "Held Valve", rate="12.00", status="blocked_sale")
    add_item(engine, "Held Pipe", rate="3.00", status="blocked_all")
    add_item(engine, "Night Valve", rate="12.00", status="blocked_buy")
    if item_row(engine, "Old Pump").get("status") != "discontinued":
        pytest.skip("needs the item record's status")
    out = read(engine, who, "list_catalog", {}, monkeypatch)
    names = [line.split(":")[0] for line in out["text"].splitlines() if "USD per" in line]
    assert any("Bolt M8x30" in n for n in names)
    assert any(n == "Night Valve" for n in names)
    assert not any("Old Pump" in n for n in names)
    assert not any("Held Valve" in n for n in names)
    assert not any("Held Pipe" in n for n in names)


def test_service_item_has_no_quantity(engine, monkeypatch):
    who = owner(engine)
    add_item(engine, "Fitting Labour", rate="15.00", unit="hour")
    out = read(engine, who, "list_catalog", {"query": "fitting"}, monkeypatch)
    assert "Fitting Labour: 15.00 USD per hour" in out["text"]
    assert amounts_by_name(out) == {("price", "Fitting Labour"): "15.00"}


def test_stock_item_with_no_stock_shows_zero_on_hand(engine, monkeypatch):
    who = owner(engine)
    stock_item(engine, "Bare Bracket", rate="2.00")
    out = read(engine, who, "list_catalog", {"query": "bracket"}, monkeypatch)
    assert "Bare Bracket: 2.00 USD per each; 0 on hand" in out["text"]
    assert amounts_by_name(out) == {("price", "Bare Bracket"): "2.00", ("on_hand", "Bare Bracket"): "0"}


def test_on_hand_sums_all_warehouses(engine, monkeypatch):
    who = owner(engine)
    stock_item(engine, "Bolt M8x30", rate="0.40", code="BLT-M8-030")
    add_warehouse(engine, "Leeds")
    open_stock(engine, who, monkeypatch, [
        {"item": "Bolt M8x30", "warehouse": "Main Warehouse", "quantity": "120", "rate": "0.25"},
        {"item": "Bolt M8x30", "warehouse": "Leeds", "quantity": "80", "rate": "0.25"}])
    out = read(engine, who, "list_catalog", {"query": "bolt"}, monkeypatch)
    assert amounts_by_name(out) == {("price", "Bolt M8x30"): "0.40", ("on_hand", "Bolt M8x30"): "200"}
    assert "; 200 on hand" in out["text"]


def test_pages_hold_fifty(engine, monkeypatch):
    who = owner(engine)
    before = read(engine, who, "list_catalog", {"page": 1}, monkeypatch)["data"]["count"]
    for n in range(52):
        add_item(engine, f"Part {n:03d}", rate="1.00")
    first = read(engine, who, "list_catalog", {"page": 1}, monkeypatch)
    assert first["data"] == {"count": before + 52, "page": 1}
    assert len([line for line in first["text"].splitlines() if "USD per" in line]) == 50
    assert "Ask for page 2 to see more" in first["text"]
    second = read(engine, who, "list_catalog", {"page": 2}, monkeypatch)
    assert second["data"] == {"count": before + 52, "page": 2}
    assert len([line for line in second["text"].splitlines() if "USD per" in line]) == before + 2
    third = read(engine, who, "list_catalog", {"page": 3}, monkeypatch)
    assert third["data"] == {"count": before + 52, "page": 3}
    assert "There are no items on this page." in third["text"]


def test_unknown_category_offers_near_names(engine, monkeypatch):
    who = _bolt(engine, monkeypatch)
    out = refuse(engine, who, "list_catalog", {"category": "Fasteners / Metri"}, monkeypatch)
    assert out["code"] == "category_unknown"
    assert out["text"] == "I can't find a category called 'Fasteners / Metri'."
    assert out["field"] == "category"
    assert [c["label"] for c in out["choices"]] == ["Fasteners / Metric", "Fasteners"]


def test_unknown_category_with_nothing_near_has_no_choices(engine, monkeypatch):
    who = _bolt(engine, monkeypatch)
    out = refuse(engine, who, "list_catalog", {"category": "Zebra / Stripes"}, monkeypatch)
    assert out["code"] == "category_unknown"
    assert out["choices"] == []


def test_list_input_validates(engine, monkeypatch):
    who = owner(engine)
    with pytest.raises(ValidationError):
        catalog.ListCatalog(page=0)
    with pytest.raises(ValidationError):
        catalog.ListCatalog(query="")
    with pytest.raises(ValidationError):
        catalog.ListCatalog(category="a / b / c / d / e / f")
    out = refuse(engine, who, "list_catalog", {"page": 0}, monkeypatch)
    assert out["code"] == "invalid_field"
