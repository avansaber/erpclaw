"""The place for country packs: the manifest declares its countries, the loader refuses two packs for one
country, set-up asks the place which pack serves the stated country, and a bill asks the place whether a
pack serving its country is switched on in these books. Five scenarios, each through the door or the loader,
never a unit test of an inner helper alone."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select

import service_plugins as sp
from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, models as m, plugins, setup
from erpclaw_core.plugins import REGISTRY, Plugin, Registry, install_record
from test_plugins import refused

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "packages" / "erpclaw-core" / "src" / "erpclaw_core"
BILLS = ROOT / "plugins" / "erpclaw-purchases" / "src" / "erpclaw_purchases" / "bills.py"

SUPPLIER = "City Power"
BILL_DATE = "2026-11-10"
DUE_DATE = "2026-12-10"


@pytest.fixture(autouse=True)
def _loaded_registry():
    plugins.load_plugins()


def _pack(name: str, countries: list[str], kind: str = "country-pack") -> Plugin:
    return Plugin(manifest=sp.manifest(name, countries=countries), kind=kind, artifact_digest="0" * 64)


def test_two_packs_for_one_country_are_refused():
    """Two packs for one country refuse at load with both names; a code that is not two
    upper-case letters refuses; a plugin that is not a country pack may not declare countries."""
    text = refused(_pack("zz", ["US"]))
    assert "Country US is already served by usa; zz declares it too." in text
    for bad in (["us"], ["USA"], ["U1"], ["U"]):
        with pytest.raises(ValidationError):
            sp.manifest("zz", countries=bad)
    text = refused(_pack("zz", ["DE"], kind="business-module"))
    assert "declares countries but is not a country-pack" in text


def test_lookup_names_the_pack_for_a_country():
    """The lookup upper-cases the code and answers the one pack serving it, else none."""
    from erpclaw_core.plugins import pack_for_country

    assert pack_for_country("US") == "usa"
    assert pack_for_country("us") == "usa"
    assert pack_for_country("DE") is None
    assert pack_for_country(None) is None


def _literals(path: Path) -> list[str]:
    tree = ast.parse(path.read_text())
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def test_no_pack_name_in_core_setup_files():
    """No string literal names the pack in the set-up files or the bills file; the first-party
    list and the contract page are exempt, and the seed row on the contract page stays."""
    for path in (CORE / "company_contracts.py", CORE / "core_contracts.py", BILLS):
        bad = [s for s in _literals(path) if s == "usa" or s.startswith("usa.")]
        assert bad == [], (path, bad)
    contract_page = CORE / "plugin_contract.md"
    if not contract_page.exists():
        pytest.skip("the contract page is not in this copy of the code")
    assert "`usa.seed_us_books`" in contract_page.read_text()


def _books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    owner = door.person(eng)
    card = door.act(eng, "set_up_company", {
        "name": "Lookup Co", "currency": "USD",
        "fiscal_year_start_month": 1, "date_order": "MDY",
        "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(eng, "add_supplier", {"name": SUPPLIER}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    return eng, owner


def _add_tax(eng, owner, name):
    card = door.act(eng, "add_tax_rate", {"name": name, "kind": "purchase", "rate": "6"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"


def test_bill_refusal_follows_the_enabled_pack(monkeypatch):
    """With a planted pack named zz serving US in place of the shipped pack, a taxed bill is
    refused tax_not_for_us_bill with the same text and nothing changes; an untaxed bill posts."""
    eng, owner = _books(monkeypatch)
    try:
        _add_tax(eng, owner, "P6")
        zz = _pack("zz", ["US"])
        Registry().fill([REGISTRY.plugins[n] for n in REGISTRY.order if n != "usa"] + [zz])
        monkeypatch.setitem(REGISTRY.plugins, "zz", zz)
        monkeypatch.delitem(REGISTRY.plugins, "usa")
        monkeypatch.setattr(REGISTRY, "order", [n for n in REGISTRY.order if n != "usa"] + ["zz"])
        with eng.begin() as conn:
            conn.execute(delete(m.plugin_install).where(m.plugin_install.c.name == "usa"))
            install_record(conn, zz)
        before = snapshot(eng)
        out = door.act(eng, "record_bill", {
            "supplier": SUPPLIER,
            "lines": [{"account": "Electricity", "amount": "250.00", "taxes": ["P6"]}],
            "date": BILL_DATE, "due_date": DUE_DATE}, owner)
        assert out["kind"] == "refusal" and out["code"] == "tax_not_for_us_bill", out
        assert out["text"] == "US sales tax on a bill is part of the cost. Enter the line total with no tax."
        assert changes(before, snapshot(eng)) == {}
        card = door.act(eng, "record_bill", {
            "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "250.00"}],
            "date": BILL_DATE, "due_date": DUE_DATE}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    finally:
        drop_everything(eng)
        eng.dispose()


def test_setup_without_any_pack_uses_the_standard_chart(monkeypatch):
    """With no pack serving US loaded, set-up for US lays the standard chart and does not
    crash; the card shows no pack rows and the shipped pack stays off."""
    monkeypatch.setenv("TZ", "UTC")
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        with eng.connect() as conn:
            cid = conn.execute(select(m.company.c.id)).scalar_one()
        monkeypatch.delitem(REGISTRY.plugins, "usa")
        monkeypatch.setattr(REGISTRY, "order", [n for n in REGISTRY.order if n != "usa"])
        card = door.act(eng, "set_up_company",
                        {"name": "No Pack Co", "currency": "USD", "country": "US"}, owner)
        assert card["kind"] == "card", card
        rows = {r["label"]: r["value"] for r in card["rows"]}
        assert rows["Country"] == "US"
        assert "Chart" not in rows and "Tax" not in rows
        assert card["books"][0]["text"].startswith("Your chart of accounts: 33 accounts")
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        with eng.connect() as conn:
            numbers = set(conn.execute(select(m.account.c.number).where(
                m.account.c.company_id == cid)).scalars())
            assert conn.execute(select(m.plugin_install.c.status).where(
                m.plugin_install.c.name == "usa")).scalar_one() == "disabled"
        assert numbers == {r[0] for r in setup.CHART}
        assert len(numbers) == 33
    finally:
        drop_everything(eng)
        eng.dispose()
