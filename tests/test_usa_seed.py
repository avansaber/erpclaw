"""US chart and checked state rates: the seed functions on fresh made-up books."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import func, select

from conftest import file_books

from erpclaw_core import approvals, models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.contracts import Card, Input, Preview, Result, WriteContract
from erpclaw_core.plugins import REGISTRY, Registry, enable_plugin, is_enabled
from erpclaw_core.setup import create_company
from erpclaw_tax import rates as r
from erpclaw_tax import tables_rates as t
from erpclaw_tax.compute import ComputeIn, compute_fn
from erpclaw_usa.seed import apply_usa_chart, seed_usa_rates


def _account_count(engine, cid) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.account).where(
            m.account.c.company_id == cid)).scalar_one()


def _tax_count(engine, cid) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(t.tax_rate).where(
            t.tax_rate.c.company_id == cid)).scalar_one()


def _account_by_number(engine, cid, number) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(m.account).where(
            m.account.c.company_id == cid, m.account.c.number == number)).mappings().one())


def _apply(engine, cid) -> dict:
    with engine.begin() as conn:
        return apply_usa_chart(company_ctx(conn, company_id=cid))


class SeedSelection(Input):
    checked_only: bool = False


def _seed(engine, cid, **fields) -> dict:
    def commit(ctx, inp, key):
        return Result("Seeded state rates.", seed_usa_rates(ctx, checked_only=inp.checked_only))

    contract = WriteContract(
        "seed_state_rates", "usa", "write", "Seed state rates.", SeedSelection,
        preview=lambda ctx, inp: Preview(Card("Seed state rates", [], []), "seed"),
        commit=commit, find_by_operation_key=lambda ctx, key: None,
        read_set=lambda ctx, inp: [], moves_money=False)
    usa = REGISTRY.plugins["usa"]
    manifest = usa.manifest.model_copy(update={"contracts": {**usa.manifest.contracts, contract.name: "write"}})
    with_seed_card = replace(usa, manifest=manifest, contracts=[*usa.contracts, contract])
    registered = Registry()
    registered.fill([with_seed_card if app.name == "usa" else app for app in REGISTRY.plugins.values()])
    with engine.begin() as conn:
        if not is_enabled(conn, "usa"):
            enable_plugin(conn, "usa")
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(REGISTRY.contracts, contract.name, registered.contracts[contract.name])
        patch.setitem(REGISTRY.contract_plugin, contract.name, "usa")
        card = approvals.propose(engine, contract, fields, company_id=cid)
        result = approvals.approve(engine, card.approval_id, card.digest)
    assert result.status == "committed", result
    return result.data


def test_apply_usa_chart_replaces_base_with_us(engine):
    engine = file_books(engine)
    cid = create_company(engine, "US Chart Co")
    assert _account_count(engine, cid) == 33
    out = _apply(engine, cid)
    assert out == {"accounts": 62}
    assert _account_count(engine, cid) == 68
    assert _account_by_number(engine, cid, "1100")["name"] == "Bank"
    assert _account_by_number(engine, cid, "1200")["name"] == "Accounts Receivable"
    assert _account_by_number(engine, cid, "2100")["name"] == "Accounts Payable"
    assert _account_by_number(engine, cid, "4100")["name"] == "Sales"
    # US additions the base chart lacks.
    assert _account_by_number(engine, cid, "1110")["name"] == "Cash on Hand"
    assert _account_by_number(engine, cid, "1410")["name"] == "Land"
    assert _account_by_number(engine, cid, "2110")["name"] == "Accrued Expenses"
    assert _account_by_number(engine, cid, "3110")["name"] == "Common Stock"
    # Groups kept.
    for number in ("1000", "2000", "3000", "4000", "5000", "6000"):
        assert _account_by_number(engine, cid, number)["is_group"] is True
    # A second run replaces the same rows and returns the same count.
    assert _apply(engine, cid) == {"accounts": 62}
    assert _account_count(engine, cid) == 68


def test_apply_usa_chart_refused_when_posting_exists(engine):
    with engine.connect() as conn:
        before = conn.execute(select(func.count()).select_from(m.account)).scalar_one()
        ctx = company_ctx(conn)
        demo_cid = ctx.company_id
    assert _account_count(engine, demo_cid) == 33
    with engine.begin() as conn:
        with pytest.raises(Refusal) as exc:
            apply_usa_chart(company_ctx(conn))
    assert exc.value.code == "postings_exist"
    with engine.connect() as conn:
        after = conn.execute(select(func.count()).select_from(m.account)).scalar_one()
    assert after == before
    assert _account_count(engine, demo_cid) == 33


def test_seed_usa_rates_creates_rates_with_accounts(engine):
    engine = file_books(engine)
    cid = create_company(engine, "US Rates Co")
    _apply(engine, cid)
    out = _seed(engine, cid)
    assert len(out["rates"]) == 10
    assert out["rates"][0] == "Ohio 5.75%"
    assert "US ST 0%" in out["rates"]
    assert _tax_count(engine, cid) == 10
    assert _account_count(engine, cid) == 78
    with engine.connect() as conn:
        rows = {row["name"]: dict(row) for row in conn.execute(
            select(t.tax_rate).where(t.tax_rate.c.company_id == cid)).mappings()}
    assert rows["US ST 0%"]["rate"] == "0"
    for name, row in rows.items():
        assert row["kind"] == "sale" and row["type"] == "percent", name
        assert row["price_included"] is False and row["active"] is True, name
        assert row["source"] is None and row["checked_on"] is None, name
    assert _account_by_number(engine, cid, "2210")["name"] == "Tax payable \u2014 Ohio 5.75%"
    for number in ("2210", "2211", "2212", "2213", "2214", "2215", "2216", "2217", "2218", "2219"):
        acct = _account_by_number(engine, cid, number)
        assert acct["root_type"] == "liability" and acct["name"].startswith("Tax payable \u2014 ")
    with engine.connect() as conn:
        listed = r.run_list_tax_rates(company_ctx(conn, company_id=cid), r.ListTaxRates())
    assert len(listed.data["rows"]) == 10
    assert {row["checked"] for row in listed.data["rows"]} == {"not checked"}
    # Second run changes nothing.
    assert _seed(engine, cid) == {"rates": []}
    assert _tax_count(engine, cid) == 10
    assert _account_count(engine, cid) == 78


def test_seed_usa_rates_checked_only_seeds_nothing_when_unchecked(engine):
    engine = file_books(engine)
    cid = create_company(engine, "US Checked Co")
    _apply(engine, cid)
    assert _seed(engine, cid, checked_only=True) == {"rates": []}
    assert _tax_count(engine, cid) == 0
    assert _account_count(engine, cid) == 68


def test_tax_compute_with_ohio_rate(engine):
    engine = file_books(engine)
    cid = create_company(engine, "US Compute Co")
    _apply(engine, cid)
    _seed(engine, cid)
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        out = compute_fn(ctx, ComputeIn(customer_id=None, document="invoice", date=ctx.today, lines=[
            {"line": 1, "net": "200.00", "quantity": "1", "taxes": ["Ohio 5.75%"]},
        ]))
    assert out["lines"][0]["base"] == "200.00"
    assert [(entry["tax"], entry["base"], entry["amount"]) for entry in out["lines"][0]["taxes"]] == [
        ("Ohio 5.75%", "200.00", "11.50")]
    assert out["untaxed"] == "200.00"
    assert out["by_tax"] == [{"tax": "Ohio 5.75%", "base": "200.00", "amount": "11.50"}]
    assert out["total"] == "211.50"
    assert _account_by_number(engine, cid, "2210")["name"] == "Tax payable \u2014 Ohio 5.75%"


def test_readme_names_data_files_date_and_check_state():
    text = (Path(__file__).resolve().parent.parent
            / "plugins/erpclaw-usa/src/erpclaw_usa/README.md").read_text(encoding="utf-8")
    for named in ("data/usa_chart.json", "data/usa_rates.json", "THIRD_PARTY_NOTICES.md"):
        assert named in text, named
    assert "2026-11-17" in text
    for rate in ("Ohio 5.75%", "California 7.25%", "Texas 6.25%", "New York 4%", "Wisconsin 5%",
                 "Florida 6%", "Indiana 7%", "New Jersey 6.625%", "Minnesota 6.875%", "US ST 0%"):
        assert rate in text, rate
    assert text.count("not checked") >= 10
