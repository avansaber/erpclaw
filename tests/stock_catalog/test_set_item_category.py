"""Putting an item in a category: the path made, the card, the link and its refusals."""
from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.contracts import WriteContract
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_stock import catalog, tables

from catalog_setup import add_item, catalog_head, owner, play, read, refuse, receive, stock_item


def _links(engine, item_name):
    link = tables.category_item
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        item_id = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == item_name)).scalar_one()
        return conn.execute(select(link.c.category_id).where(
            link.c.company_id == ctx.company_id, link.c.item_id == item_id)).scalars().all()


def test_bolt_in_fasteners_metric_shows_price_and_on_hand(engine, monkeypatch):
    """The catalog story: Bolt M8x30 at 0.40 with 200 on hand under Fasteners."""
    who = owner(engine)
    stock_item(engine, "Bolt M8x30", rate="0.40", code="BLT-M8-030")
    card, posted = play(engine, who, "set_item_category",
                        {"item": "Bolt M8x30", "category": "Fasteners / Metric"}, monkeypatch)
    assert card["title"] == "Put an item in a category"
    assert card["rows"][0]["label"] == "Company"
    assert card["rows"][1] == {"label": "Item", "value": "Bolt M8x30", "amounts": []}
    assert card["rows"][2] == {"label": "Category", "value": "Fasteners / Metric (new: Fasteners, Metric)",
                               "amounts": []}
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    assert card["filled_in"] == []
    assert card["warnings"] == []
    assert posted["data"] == {"item": "Bolt M8x30", "category": "Fasteners / Metric"}
    assert posted["ledger"] == []
    assert posted["amounts"] == []
    assert posted["text"] == "Bolt M8x30 is now in Fasteners / Metric."
    receive(engine, who, monkeypatch, "Bolt M8x30", "200", rate="0.25")
    out = read(engine, who, "list_catalog", {"category": "Fasteners"}, monkeypatch)
    assert out["data"] == {"count": 1, "page": 1}
    assert {(a["what"], a["of"]): a["value"] for a in out["amounts"]} == {
        ("price", "Bolt M8x30"): "0.40", ("on_hand", "Bolt M8x30"): "200"}
    assert f"{catalog_head(engine, 'Bolt M8x30')}: 0.40 USD per each; 200 on hand" in out["text"]


def test_second_item_into_an_existing_level(engine, monkeypatch):
    who = owner(engine)
    stock_item(engine, "Bolt M8x30", code="BLT-M8-030")
    stock_item(engine, "Nut M8", rate="0.10", code="NUT-M8-010")
    play(engine, who, "set_item_category",
         {"item": "Bolt M8x30", "category": "Fasteners / Metric"}, monkeypatch)
    card, posted = play(engine, who, "set_item_category",
                        {"item": "Nut M8", "category": "Fasteners / Metric"}, monkeypatch)
    assert card["rows"][2] == {"label": "Category", "value": "Fasteners / Metric", "amounts": []}
    assert posted["data"] == {"item": "Nut M8", "category": "Fasteners / Metric"}
    assert len(_links(engine, "Nut M8")) == 1


def test_joining_an_existing_level_keeps_its_stored_name(engine, monkeypatch):
    who = owner(engine)
    stock_item(engine, "Bolt M8x30", code="BLT-M8-030")
    play(engine, who, "set_item_category",
         {"item": "Bolt M8x30", "category": "Fasteners / Metric"}, monkeypatch)
    stock_item(engine, "Nut M8", rate="0.10")
    _card, posted = play(engine, who, "set_item_category",
                         {"item": "Nut M8", "category": "fasteners / metric"}, monkeypatch)
    assert posted["data"] == {"item": "Nut M8", "category": "Fasteners / Metric"}


def test_an_item_in_two_categories(engine, monkeypatch):
    who = owner(engine)
    stock_item(engine, "Bolt M8x30", rate="0.40", code="BLT-M8-030")
    play(engine, who, "set_item_category",
         {"item": "Bolt M8x30", "category": "Fasteners / Metric"}, monkeypatch)
    card, posted = play(engine, who, "set_item_category",
                        {"item": "Bolt M8x30", "category": "Tools / Hand"}, monkeypatch)
    assert card["rows"][2]["value"] == "Tools / Hand (new: Tools, Hand)"
    assert posted["data"] == {"item": "Bolt M8x30", "category": "Tools / Hand"}
    assert len(_links(engine, "Bolt M8x30")) == 2
    assert read(engine, who, "list_catalog", {"category": "Fasteners"}, monkeypatch)["data"] == {
        "count": 1, "page": 1}
    assert read(engine, who, "list_catalog", {"category": "Tools"}, monkeypatch)["data"] == {
        "count": 1, "page": 1}


def test_putting_an_item_where_it_already_is_is_refused(engine, monkeypatch):
    who = owner(engine)
    stock_item(engine, "Bolt M8x30", code="BLT-M8-030")
    play(engine, who, "set_item_category",
         {"item": "Bolt M8x30", "category": "Fasteners / Metric"}, monkeypatch)
    out = refuse(engine, who, "set_item_category",
                 {"item": "Bolt M8x30", "category": "Fasteners / Metric"}, monkeypatch)
    assert out["code"] == "already_in_category"
    assert out["text"] == "Bolt M8x30 is already in Fasteners / Metric."


def test_an_unknown_item_is_refused(engine, monkeypatch):
    who = owner(engine)
    out = refuse(engine, who, "set_item_category",
                 {"item": "Bolt M8x30", "category": "Fasteners / Metric"}, monkeypatch)
    assert out["code"] == "item_unknown"


def test_a_card_made_twice_ends_as_superseded(engine):
    """The approval recomputes the card: a link that landed meanwhile supersedes it."""
    stock_item(engine, "Bolt M8x30", code="BLT-M8-030")
    load_plugins()
    contract = REGISTRY.contracts["set_item_category"]
    args = {"item": "Bolt M8x30", "category": "Fasteners / Metric"}
    first = approvals.propose(engine, contract, args)
    assert first.status == "card", first
    second = approvals.propose(engine, contract, args)
    done = approvals.approve(engine, second.approval_id, second.digest)
    assert done.status == "committed", done
    out = approvals.approve(engine, first.approval_id, first.digest)
    assert out.status == "superseded", out
    assert out.data["code"] == "already_in_category"


def test_card_token_binds_item_path_and_new_levels(engine, monkeypatch):
    stock_item(engine, "Bolt M8x30", code="BLT-M8-030")
    who = owner(engine)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        inp = catalog.SetItemCategory(item="Bolt M8x30", category="Fasteners / Metric")
        first = catalog.preview_set_item_category(ctx, inp)
        assert catalog.preview_set_item_category(ctx, inp).state_token == first.state_token
    play(engine, who, "set_item_category",
         {"item": "Bolt M8x30", "category": "Fasteners"}, monkeypatch)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        inp = catalog.SetItemCategory(item="Bolt M8x30", category="Fasteners / Metric")
        assert catalog.preview_set_item_category(ctx, inp).state_token != first.state_token


def test_both_tools_are_registered():
    load_plugins()
    assert REGISTRY.contracts["set_item_category"] is catalog.SET_ITEM_CATEGORY
    assert REGISTRY.contracts["list_catalog"] is catalog.LIST_CATALOG


def test_write_declares_no_money_and_its_date_sentence():
    load_plugins()
    contract = REGISTRY.contracts["set_item_category"]
    assert isinstance(contract, WriteContract)
    assert contract.moves_money is False
    assert contract.no_date_reason == {"en": "putting an item in a category posts nothing."}
    assert contract.amounts == ()


def test_module_places_both_tools():
    assert catalog.DECLARES == {
        "tool_areas": {"set_item_category": catalog.ToolPlace(area="stock", place=100),
                       "list_catalog": catalog.ToolPlace(area="stock", place=110)}}
    assert [(c.name, c.effect) for c in catalog.CONTRACTS] == [
        ("set_item_category", "write"), ("list_catalog", "read")]
    assert catalog.CONTRACTS[0] is catalog.SET_ITEM_CATEGORY
    assert catalog.CONTRACTS[1] is catalog.LIST_CATALOG


def test_path_is_stored_trimmed():
    inp = catalog.SetItemCategory(item="Bolt M8x30", category="  Fasteners  /  Metric ")
    assert inp.category == "Fasteners / Metric"
    assert catalog.parse_category_path("Fasteners / Metric") == ["Fasteners", "Metric"]


@pytest.mark.parametrize("path", ["", "   ", "Fasteners // Metric", "/ Metric", "Fasteners / ",
                                  "a / b / c / d / e / f", "x" * 141, "ok / " + "y" * 141])
def test_bad_paths_are_invalid(path):
    with pytest.raises(ValidationError):
        catalog.SetItemCategory(item="Bolt M8x30", category=path)
    with pytest.raises(ValueError):
        catalog.parse_category_path(path)


def test_single_level_path_is_valid():
    assert catalog.parse_category_path("Fasteners") == ["Fasteners"]
    inp = catalog.SetItemCategory(item="Bolt M8x30", category="Fasteners")
    assert inp.category == "Fasteners"
