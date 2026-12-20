"""The door's front rules: person, exact money, fields, lookup, start and silence."""
from __future__ import annotations

import inspect
import json
import uuid

import pytest
from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY

from bookdiff import assert_changes, snapshot
from conftest import empty_books


def _owner(engine):
    return door.person(engine)


def _second(engine, name="amina", permissions=("view", "draft", "approve", "post")):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, name, list(permissions), [cid])
    return door.person(engine, name)


INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "5"}]}


def test_no_person_is_refused_for_act_approve_and_decline(engine):
    owner = _owner(engine)
    assert door.act(engine, "list_items", {}, None)["code"] == "no_person"
    assert door.act(engine, "list_items", {}, {})["code"] == "no_person"
    card = door.act(engine, "create_invoice", dict(INVOICE), owner,
                    conversation_id=str(uuid.uuid4()))
    assert card["kind"] == "card"
    refused = door.approve(engine, card["card_id"], card["digest"], None)
    assert (refused["kind"], refused["code"]) == ("refusal", "no_person")
    refused = door.approve(engine, card["card_id"], card["digest"], {"name": "nobody"})
    assert refused["code"] == "no_person"
    refused = door.decline(engine, card["card_id"], None)
    assert (refused["kind"], refused["code"]) == ("refusal", "no_person")


def test_float_is_refused_before_lookup_with_path_and_text(engine):
    owner = _owner(engine)
    fields = {"customer": "Acme Corporation",
              "items": [{"item": "Copper Wire", "quantity": "5", "rate": 28.5}]}
    refused = door.act(engine, "create_invoice", fields, owner)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "not_exact"
    assert refused["field"] == "items.0.rate"
    assert refused["text"] == 'items.0.rate must be sent as text, like "28.50".'
    unknown = door.act(engine, "no_such_action", {"rate": 1.5}, owner)
    assert unknown["code"] == "not_exact"


def test_whole_numbers_and_bools_pass_the_exact_check(engine):
    owner = _owner(engine)
    read = door.act(engine, "list_items", {"page": 1}, owner)
    assert read["kind"] == "read"
    card = door.act(engine, "create_invoice",
                    {"customer": "Acme Corporation",
                     "items": [{"item": "Copper Wire", "quantity": 5}],
                     "submit": True, "email": False}, owner)
    assert card["kind"] == "card"


def test_bad_field_is_refused_with_its_path(engine):
    owner = _owner(engine)
    refused = door.act(engine, "list_items", {"bogus": 1}, owner)
    assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "invalid_field", "bogus")
    refused = door.act(engine, "create_invoice",
                       {"customer": "Acme Corporation",
                        "items": [{"item": "Copper Wire", "quantity": "many"}]}, owner)
    assert refused["code"] == "invalid_field"
    assert refused["field"] == "items.0.quantity"


def test_unknown_action_returns_nothing_fits_with_tool_names(engine):
    owner = _owner(engine)
    result = door.act(engine, "run_payroll", {}, owner)
    assert result["kind"] == "nothing_fits"
    assert result["action"] == "run_payroll"
    assert result["text"] == "ERPClaw has no action called run_payroll. Nothing was changed."
    assert result["actions"] == [t["function"]["name"] for t in door.tools(engine, owner)]


def test_planned_action_returns_nothing_fits(engine, monkeypatch):
    owner = _owner(engine)
    monkeypatch.setattr(REGISTRY.contracts["add_customer"], "planned", "Wave X")
    result = door.act(engine, "add_customer", {"name": "Zed"}, owner)
    assert result["kind"] == "nothing_fits"
    assert result["actions"] == [t["function"]["name"] for t in door.tools(engine, owner)]


def test_switched_off_plugin_returns_switch_on(engine):
    from erpclaw_core import plugins as plug

    owner = _owner(engine)
    with engine.begin() as conn:
        if "manufacturing" in plug.enabled_plugins(conn):
            plug.disable_plugin(conn, "manufacturing")
    result = door.act(engine, "mfg_bom_save",
                      {"finished_item": "Widget", "lines": [{"component": "Copper Wire", "qty": "2"}]},
                      owner)
    assert result["kind"] == "switch_on"
    assert result["plugin"] == "manufacturing"
    assert result["title"] == "Manufacturing"
    assert result["text"] == "Manufacturing is not switched on in these books. A card can switch it on."
    assert result["next_action"] == "switch_on_plugin"
    assert result["next_fields"] == {"plugin": "manufacturing"}


def test_read_returns_figures_and_writes_nothing(engine):
    owner = _owner(engine)
    before = snapshot(engine)
    read = door.act(engine, "get_metric", {"metric": "receivables"}, owner)
    assert read["kind"] == "read"
    assert read["action"] == "get_metric"
    assert read["fields"] == {"metric": "receivables"}
    assert isinstance(read["text"], str) and read["text"]
    assert read["data"]["metric"] == "receivables"
    assert isinstance(read["amounts"], list) and read["amounts"]
    assert read["source"] is None
    assert_changes(before, snapshot(engine), {})


@pytest.mark.postgres_only("roles and grants")
def test_read_without_view_is_forbidden(engine):
    reader = _second(engine, "viewer", ("draft",))
    refused = door.act(engine, "get_metric", {"metric": "receivables"}, reader)
    assert (refused["kind"], refused["code"]) == ("refusal", "forbidden")


@pytest.mark.postgres_only("roles and grants")
def test_change_without_draft_is_forbidden(engine):
    viewer = _second(engine, "reader", ("view",))
    refused = door.act(engine, "create_invoice", dict(INVOICE), viewer)
    assert (refused["kind"], refused["code"]) == ("refusal", "forbidden")


def test_change_returns_card_and_only_approvals_grows(engine):
    owner = _owner(engine)
    before = snapshot(engine)
    card = door.act(engine, "create_invoice", dict(INVOICE), owner,
                    conversation_id=str(uuid.uuid4()))
    assert card["kind"] == "card"
    assert set(card) >= {"card_id", "digest", "action", "approvable", "replaces", "prepared_by",
                         "prepared_at", "fields", "filled_in", "title", "currency", "rows",
                         "books", "warnings", "footer"}
    assert card["fields"] == dict(INVOICE)
    assert card["filled_in"] == [{"field": "items.0.rate", "value": "28.00", "why": "list_price",
                                          "text": "28.00: you did not send items.0.rate, and the list price is 28.00."}]
    assert_changes(before, snapshot(engine), {"approval": {"added": [{"contract": "create_invoice"}]}})


def test_door_takes_no_sentence():
    for fn in (door.act, door.approve, door.decline, door.tools, door.waiting,
               door.person, door.books, door.books_marked):
        params = set(inspect.signature(fn).parameters)
        assert not (params & {"sentence", "owner_words", "words", "text", "say"}), fn.__name__


def test_card_id_and_digest_stay_out_of_text_data_and_amounts(engine):
    owner = _owner(engine)
    card = door.act(engine, "create_invoice", dict(INVOICE), owner)
    rest = {k: v for k, v in card.items() if k not in ("card_id", "digest")}
    leaked = json.dumps(rest)
    assert card["card_id"] not in leaked and card["digest"] not in leaked
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted"
    rest = {k: v for k, v in posted.items() if k not in ("card_id",)}
    leaked = json.dumps(rest)
    assert card["card_id"] not in leaked and card["digest"] not in leaked


def test_person_unknown_and_disabled(engine):
    with pytest.raises(Refusal) as exc:
        door.person(engine, "nobody-there")
    assert exc.value.code == "no_principal"
    with engine.begin() as conn:
        administration.disable(conn, "owner")
    with pytest.raises(Refusal) as exc:
        door.person(engine, "owner")
    assert exc.value.code == "forbidden"


def test_books_reports_company_currency_today_and_setup(engine):
    books = door.books(engine)
    assert books == {"company": "Stark Manufacturing", "currency": "USD",
                     "today": "2026-10-26", "set_up": True}


def test_start_rule_blocks_every_function_but_books_marked(monkeypatch):
    from erpclaw_core.setup import create_company

    eng = empty_books()
    try:
        create_company(eng, "No Mark Co")
        assert door.books_marked(eng) is False
        with eng.begin() as conn:
            from erpclaw_core import principals as pr

            owner_row = pr.owner(conn)
        for call in (lambda: door.act(eng, "list_items", {}, owner_row),
                     lambda: door.approve(eng, "x", "y", owner_row),
                     lambda: door.decline(eng, "x", owner_row),
                     lambda: door.tools(eng, owner_row),
                     lambda: door.waiting(eng, owner_row),
                     lambda: door.person(eng),
                     lambda: door.books(eng)):
            with pytest.raises(door.StartRefused) as exc:
                call()
            assert exc.value.code == "test_date_on_real_books"
        monkeypatch.delenv("ERPCLAW_TODAY")
        assert door.books(eng)["set_up"] is True
    finally:
        eng.dispose()
