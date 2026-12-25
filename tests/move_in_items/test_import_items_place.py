"""The item import asks for the place, as the item card does, and does not make one by itself."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core.common import company_ctx
from erpclaw_stock import service as stock_service
from erpclaw_stock import tables as st
from move_in_items_fixtures import fresh_books, hold_csv, item_fields, play, refuse

HEAD = "Item,Price,Unit,Kind,Valuation,Warehouse,Old ID\n"
NO_PLACE = HEAD + "Brass Rod,30.00,each,stock,fifo,,I-009\n"


@pytest.fixture
def books(monkeypatch):
    with fresh_books(monkeypatch) as pair:
        yield pair


def test_with_no_warehouse_and_none_named_the_card_shows_the_one_it_makes(books):
    eng, owner = books
    hold_csv(eng, owner["name"], "nowhere.csv", NO_PLACE)
    card = door.act(eng, "import_movein_items", item_fields("nowhere.csv"), owner)
    assert card["kind"] == "card", card
    lines = {row["label"]: row["value"] for row in card["rows"]}
    assert lines["Warehouse"] == "Create Main Warehouse as the company's default warehouse"


def test_an_unknown_place_in_the_field_is_named_in_the_text(books):
    eng, owner = books
    hold_csv(eng, owner["name"], "nowhere.csv", NO_PLACE)
    fields = {**item_fields("nowhere.csv"), "warehouse": "Back Room"}
    refused = refuse(eng, owner, "import_movein_items", fields)
    assert refused["text"] == "Row 2: there is no warehouse called Back Room; add it first."
    assert refused["choices"] == [{"label": "Create Main Warehouse", "fields": {"warehouse": "Main Warehouse"}}]


def test_the_answer_makes_the_warehouse_on_the_card(books):
    eng, owner = books
    hold_csv(eng, owner["name"], "nowhere.csv", NO_PLACE)
    fields = {**item_fields("nowhere.csv"), "warehouse": "Main Warehouse"}
    card = door.act(eng, "import_movein_items", fields, owner)
    assert card["kind"] == "card", card
    lines = {row["label"]: row["value"] for row in card["rows"]}
    assert lines["Row 2"] == "Brass Rod, 30.00 USD per each, stock (FIFO) in Main Warehouse, old id I-009"
    assert lines["Warehouse"] == "Create Main Warehouse as the company's default warehouse"


def test_a_service_row_needs_no_place(books):
    eng, owner = books
    hold_csv(eng, owner["name"], "services.csv", HEAD + "Fitting Service,90.00,hour,service,,,I-002\n")
    fields = {**item_fields("services.csv"), "warehouse": "Main Warehouse"}
    card = door.act(eng, "import_movein_items", fields, owner)
    assert card["kind"] == "card", card


def test_two_warehouses_come_back_as_choices(books):
    eng, owner = books
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        account = ledger.account_by_type(ctx, "stock")["id"]
        stock_service.create_warehouse(ctx, "Main Warehouse", account, default=True)
        stock_service.create_warehouse(ctx, "Back Room", account, default=False)
    hold_csv(eng, owner["name"], "nowhere.csv", NO_PLACE)
    refused = refuse(eng, owner, "import_movein_items", item_fields("nowhere.csv"))
    assert refused["text"] == "Row 2: which warehouse? Main Warehouse, Back Room."
    assert refused["choices"] == [{"label": "Main Warehouse", "fields": {"warehouse": "Main Warehouse"}},
                                  {"label": "Back Room", "fields": {"warehouse": "Back Room"}}]


def test_approving_the_card_makes_the_warehouse_and_the_item_uses_it(books):
    eng, owner = books
    hold_csv(eng, owner["name"], "nowhere.csv", NO_PLACE)
    fields = {**item_fields("nowhere.csv"), "warehouse": "Main Warehouse"}
    play(eng, owner, "import_movein_items", fields)
    with eng.connect() as conn:
        made = conn.execute(select(st.warehouse.c.name, st.warehouse.c.id)).all()
        assert [row.name for row in made] == ["Main Warehouse"]
        default = conn.execute(select(st.stock_item.c.default_warehouse_id)).scalar_one()
    assert default == made[0].id
