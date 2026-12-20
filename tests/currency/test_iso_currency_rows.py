"""New books keep their currencies as ISO 4217 has them. Through the door on made-up books.

The owner sees ISO's codes and names: the set-up refusal lists every code of list one with numeric minor units and
the withdrawn codes of list three, never the "N.A." units (XXX stays an unknown currency) nor CNH and ZIG, which are
not ISO codes. New books hold all eight codes ISO added since the earlier seed, because every scale check of new
books lists them. The set-up card names the currency as ISO does, and books in a code that ISO added (VED, Bolívar
Soberano) invoice at its two places through every scale check of the database.
"""
from __future__ import annotations

import importlib.util

import pytest
from sqlalchemy import select

from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.migrate import CORE_VERSIONS
from erpclaw_core.money import MINOR_UNITS

from conftest import drop_everything, empty_books

ADDED = {"BOV", "CHE", "CHW", "MXV", "USN", "VED", "XAD", "ZWG"}  # list one's codes the earlier seed lacked
WITHDRAWN = {"ANG", "BGN", "BYR", "CUC", "HRK", "LTL", "LVL", "MRO", "SLL", "STD", "VEF"}  # from list three
NOT_AMOUNTS = {"XAG", "XAU", "XBA", "XBB", "XBC", "XBD", "XDR", "XPD", "XPT", "XSU", "XTS", "XUA", "XXX"}  # "N.A."
NOT_ISO = {"CNH", "ZIG"}
KEEP = "This can't be changed after your first posting."


@pytest.fixture
def pending():
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    try:
        yield eng, door.person(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card) -> dict:
    return {row["label"]: row["value"] for row in card["rows"]}


def _play(eng, owner, action, fields) -> dict:
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def test_new_books_offer_iso_codes_name_them_as_iso_and_invoice_in_an_added_code(pending):
    eng, owner = pending
    # The choices are the books' currency rows: ISO's, and only ISO's.
    out = door.act(eng, "set_up_company", {"name": "Gold Co"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "setup_currency_missing"), out
    offered = [c["label"] for c in out["choices"]]
    assert offered == sorted(offered) and len(offered) == 176
    assert ADDED | WITHDRAWN | {"EUR", "GBP", "JPY", "KWD", "TWD", "USD", "UYI"} <= set(offered)
    assert not (NOT_AMOUNTS | NOT_ISO) & set(offered)
    # The rows are the ISO revision's, which existing books also end with; every row's places are the engine's, and
    # the engine knows no code beyond the rows but the two that existing books may keep.
    with eng.connect() as conn:
        rows = {r.code: (r.name, r.minor_units) for r in conn.execute(select(m.currency))}
    [path] = sorted(CORE_VERSIONS.glob("*_iso_currency_rows.py"))
    spec = importlib.util.spec_from_file_location("iso_currency_rows_revision", path)
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    assert rows == {code: (name, units) for code, name, units in revision.CURRENCIES}
    assert ADDED <= set(rows)
    units = {code: places for code, (_, places) in rows.items()}
    assert units == {code: MINOR_UNITS[code] for code in offered}
    assert set(MINOR_UNITS) - set(units) == NOT_ISO
    assert (units["TWD"], units["UYI"]) == (0, 4)  # kept as books have always kept them

    for code in ("CNH", "XXX"):
        refused = door.act(eng, "set_up_company", {"name": "Gold Co", "currency": code}, owner)
        assert (refused["kind"], refused["code"], refused["text"]) == (
            "refusal", "currency_not_supported", f"ERPClaw cannot keep books in {code}."), refused
        assert [c["label"] for c in refused["choices"]] == offered

    # The card names each currency as ISO does: list one's name (without its stray space), list three's for a
    # withdrawn code.
    for code, name in (("AED", "UAE Dirham"), ("KMF", "Comorian Franc"),
                       ("HRK", "Kuna"), ("CUC", "Peso Convertible"), ("USD", "US Dollar")):
        card = door.act(eng, "set_up_company", {"name": "Gold Co", "currency": code}, owner)
        assert card["kind"] == "card", card
        assert _rows(card)["Currency"] == f"{name} ({code}). {KEEP}"

    card = door.act(eng, "set_up_company", {"name": "Gold Co", "currency": "ZWG"}, owner)
    assert _rows(card)["Currency"] == f"Zimbabwe Gold (ZWG). {KEEP}"
    card = door.act(eng, "set_up_company", {"name": "Gold Co", "currency": "VED"}, owner)
    assert _rows(card)["Currency"] == f"Bolívar Soberano (VED). {KEEP}"
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert door.books(eng)["currency"] == "VED"
    _play(eng, owner, "add_customer", {"name": "Acme Corporation"})
    _play(eng, owner, "add_item", {"name": "Copper Wire", "price": "800.25", "unit": "each", "kind": "service"})
    posted = _play(eng, owner, "create_invoice", {
        "customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2", "rate": "800.25"}]})
    assert posted["data"]["total"] == "1600.50"
    lines = [line for posting in posted["ledger"] for line in posting["lines"]]
    assert sorted(line["amount"] for line in lines) == ["1600.50", "1600.50"]
