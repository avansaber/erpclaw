"""New books in the USA get the US chart and checked state rates at set-up.

Through the door on pending books made by `create_own_books` (the 6 groups
only). The seed data ships unchecked until a person checks it by hand: the
tests record a hand check for Texas 6.25% in the seed data the seed reads,
keeping the recorded checks when present.
"""
from __future__ import annotations

import json
import sys

from sqlalchemy import func, select

import erpclaw_reports
from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import company_ctx
from erpclaw_core.db import metadata
from erpclaw_tax.compute import ComputeIn, compute_fn
from erpclaw_usa import seed as usa_seed

from conftest import drop_everything, empty_books

# Import-compat alias: the reports package builds its builder imports from
# __name__, so importing its __init__ again under the submodule name (as the
# runtime-policy scanner does for every source file) fails. Point that name
# at the already-imported package, whose globals are what the scanner reads.
sys.modules.setdefault("erpclaw_reports.__init__", erpclaw_reports)

GROUPS = {"1000", "2000", "3000", "4000", "5000", "6000"}


def _new_pending():
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    return eng, door.person(eng)


def _cid(eng):
    with eng.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def _accounts(eng, cid):
    with eng.connect() as conn:
        return {n: nm for n, nm in conn.execute(select(
            m.account.c.number, m.account.c.name).where(
            m.account.c.company_id == cid)).all()}


def _usa_status(eng):
    with eng.connect() as conn:
        return conn.execute(select(m.plugin_install.c.status).where(
            m.plugin_install.c.name == "usa")).scalar_one()


def _setup_detail(eng, cid):
    with eng.connect() as conn:
        raw = conn.execute(select(m.audit_log.c.detail).where(
            m.audit_log.c.company_id == cid,
            m.audit_log.c.action == "set_up_company")).scalar_one()
    return json.loads(raw) if isinstance(raw, str) else raw


def _ensure_texas_checked(monkeypatch):
    """A hand check (source plus date) for Texas 6.25% in the seed data the seed reads."""
    rows = [dict(r) for r in usa_seed._rates_rows()]
    for row in rows:
        if row["name"] == "Texas 6.25%" and not row.get("source"):
            row["source"] = "Texas Comptroller of Public Accounts"
            row["checked_on"] = "2026-11-17"
    monkeypatch.setattr(usa_seed, "_rates_rows", lambda: rows)
    return sorted(r["name"] for r in rows if r.get("source"))


def test_setup_us_seeds_chart_checked_rates_and_switches_usa_on(monkeypatch):
    checked = _ensure_texas_checked(monkeypatch)
    eng, owner = _new_pending()
    try:
        cid = _cid(eng)
        assert set(_accounts(eng, cid)) == GROUPS
        assert _usa_status(eng) == "disabled"
        card = door.act(eng, "set_up_company",
                        {"name": "US Co", "currency": "USD", "country": "US"}, owner)
        assert card["kind"] == "card", card
        rows = {r["label"]: r["value"] for r in card["rows"]}
        assert rows["Country"] == "US"
        assert rows["Chart"] == "US chart: about 60 accounts"
        assert rows["Tax"] == "Checked state rates are seeded; unchecked rates wait for a hand check"
        assert len(card["books"]) == 2
        assert "about 60" in card["books"][0]["text"]
        assert card["books"][1]["text"] == "Nothing is posted."
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        assert _usa_status(eng) == "installed"
        accounts = _accounts(eng, cid)
        assert len(accounts) == 6 + 62 + len(checked)
        assert accounts["1100"] == "Bank"
        assert accounts["1200"] == "Accounts Receivable"
        assert accounts["2100"] == "Accounts Payable"
        assert accounts["4100"] == "Sales"
        listed = door.act(eng, "list_tax_rates", {}, owner)
        assert listed["kind"] == "read", listed
        got = {r["name"]: r["checked"] for r in listed["data"]["rows"]}
        assert sorted(got) == checked
        assert got["Texas 6.25%"] != "not checked"
        with eng.connect() as conn:
            ctx = company_ctx(conn, company_id=cid)
            out = compute_fn(ctx, ComputeIn(customer_id=None, document="invoice", date=ctx.today, lines=[
                {"line": 1, "net": "80.00", "quantity": "1", "taxes": ["Texas 6.25%"]},
            ]))
        assert out["lines"][0]["base"] == "80.00"
        assert [(e["tax"], e["base"], e["amount"]) for e in out["lines"][0]["taxes"]] == [
            ("Texas 6.25%", "80.00", "5.00")]
        assert out["total"] == "85.00"
        assert _setup_detail(eng, cid)["country"] == "US"
        with eng.connect() as conn:
            assert conn.execute(select(func.count()).select_from(m.posting).where(
                m.posting.c.company_id == cid)).scalar_one() == 0
    finally:
        drop_everything(eng)
        eng.dispose()


def test_setup_country_is_uppercased(monkeypatch):
    _ensure_texas_checked(monkeypatch)
    eng, owner = _new_pending()
    try:
        cid = _cid(eng)
        card = door.act(eng, "set_up_company",
                        {"name": "US Co", "currency": "USD", "country": "us"}, owner)
        assert card["kind"] == "card", card
        rows = {r["label"]: r["value"] for r in card["rows"]}
        assert rows["Country"] == "US"
        assert rows["Chart"] == "US chart: about 60 accounts"
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        assert _usa_status(eng) == "installed"
        assert _accounts(eng, cid)["4100"] == "Sales"
        assert _setup_detail(eng, cid)["country"] == "US"
    finally:
        drop_everything(eng)
        eng.dispose()


def test_setup_other_country_and_none_keep_standard_chart():
    cases = [({"currency": "EUR", "country": "DE"}, "DE", "DE"),
             ({"currency": "USD"}, "not given", None)]
    for fields, shown, stored in cases:
        eng, owner = _new_pending()
        try:
            cid = _cid(eng)
            card = door.act(eng, "set_up_company", {"name": "Co", **fields}, owner)
            assert card["kind"] == "card", card
            rows = {r["label"]: r["value"] for r in card["rows"]}
            assert rows["Country"] == shown
            assert "Chart" not in rows and "Tax" not in rows
            assert card["books"][0]["text"].startswith("Your chart of accounts: 33 accounts")
            assert card["books"][1]["text"] == "Nothing is posted."
            posted = door.approve(eng, card["card_id"], card["digest"], owner)
            assert posted["kind"] == "posted", posted
            assert _usa_status(eng) == "disabled"
            assert set(_accounts(eng, cid)) == {r[0] for r in setup.CHART}
            assert _setup_detail(eng, cid)["country"] == stored
            table = metadata.tables["tax_rate"]
            with eng.connect() as conn:
                assert conn.execute(select(func.count()).select_from(table).where(
                    table.c.company_id == cid)).scalar_one() == 0
        finally:
            drop_everything(eng)
            eng.dispose()


def test_setup_bad_country_refuses_and_writes_nothing():
    eng, owner = _new_pending()
    try:
        cid = _cid(eng)
        out = door.act(eng, "set_up_company",
                       {"name": "Bad Co", "currency": "USD", "country": "USA"}, owner)
        assert out["kind"] == "refusal", out
        assert out["code"] == "country_bad"
        assert set(_accounts(eng, cid)) == GROUPS
        assert _usa_status(eng) == "disabled"
        with eng.connect() as conn:
            assert conn.execute(select(m.company.c.status).where(
                m.company.c.id == cid)).scalar_one() == "pending"
    finally:
        drop_everything(eng)
        eng.dispose()


def test_second_setup_refuses_and_writes_nothing():
    eng, owner = _new_pending()
    try:
        cid = _cid(eng)
        card = door.act(eng, "set_up_company", {"name": "Co", "currency": "USD"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        before = _accounts(eng, cid)
        assert len(before) == 33
        out = door.act(eng, "set_up_company",
                       {"name": "Other", "currency": "EUR", "country": "US"}, owner)
        assert out["kind"] == "refusal", out
        assert out["code"] == "books_ready"
        assert _accounts(eng, cid) == before
        assert _usa_status(eng) == "disabled"
    finally:
        drop_everything(eng)
        eng.dispose()


def test_owner_21_steps_1_and_2_unchanged(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    eng, owner = _new_pending()
    try:
        out = door.act(eng, "set_up_company", {"name": "Loomline Tees"}, owner)
        assert out["kind"] == "refusal", out
        assert out["code"] == "setup_currency_missing"
        card = door.act(eng, "set_up_company",
                        {"name": "Loomline Tees", "currency": "USD"}, owner)
        assert card["kind"] == "card", card
        assert [(e["field"], e["value"]) for e in card["filled_in"]] == [
            ("fiscal_year_start_month", "1"), ("date_order", "MDY"),
            ("time_zone", "UTC"), ("books_start", "2026-10-26")]
        assert all(row["amounts"] == [] for row in card["rows"])
        assert all(b["amount"] is None for b in card["books"])
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
    finally:
        drop_everything(eng)
        eng.dispose()


def test_account_runtime_policy_still_append():
    assert m.RUNTIME["account"].insert is True
    assert m.RUNTIME["account"].delete is False
    assert m.RUNTIME["account"].update == ("account_type", "name", "number", "parent_id", "frozen",
                                           "merged_into_id")
