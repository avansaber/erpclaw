"""Tax rates: the store, versions, deactivation and customer exemptions."""
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_tax import rates as r
from erpclaw_tax import tables_rates as t


def count(engine, table):
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(table)).scalar_one()


def approve_write(engine, contract, **args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    return card, approvals.approve(engine, card.approval_id, card.digest)


def listed(engine, **args):
    with engine.connect() as conn:
        return r.run_list_tax_rates(company_ctx(conn), r.ListTaxRates(**args))


def test_add_percent_sale_tax_takes_2210(engine):
    card, out = approve_write(engine, "add_tax_rate", name="OH-ST-6", kind="sale", rate="6")
    assert card.card["title"] == "Add a tax rate"
    assert ("Rate", "6%") in [tuple(x) for x in card.card["lines"]]
    assert ("Account", "Creates Tax payable \u2014 OH-ST-6 under 2000") in [tuple(x) for x in card.card["lines"]]
    assert card.card["books"] == ["Nothing posts to the books. The rate is stored for future lines."]
    assert out.status == "committed"
    with engine.connect() as conn:
        acct = conn.execute(select(m.account).where(m.account.c.number == "2210")).mappings().one()
        assert acct["name"] == "Tax payable \u2014 OH-ST-6"
        parent = conn.execute(select(m.account).where(m.account.c.id == acct["parent_id"])).mappings().one()
        assert parent["number"] == "2000"
        row = conn.execute(select(t.tax_rate)).mappings().one()
    assert row["kind"] == "sale" and row["type"] == "percent" and row["rate"] == "6"
    assert row["fixed_amount"] is None and row["price_included"] is False and row["active"] is True
    assert row["liability_account_id"] == acct["id"]
    assert listed(engine).data["rows"] == [{"name": "OH-ST-6", "rate": "6", "kind": "sale", "account": "2210",
                                            "active": True, "checked": "not checked", "items": 0,
                                            "normal": False}]


def test_add_fixed_purchase_tax_takes_2211(engine):
    approve_write(engine, "add_tax_rate", name="OH-ST-6", rate="6")
    card, out = approve_write(engine, "add_tax_rate", name="OH-BOTTLE", kind="purchase", fixed="2.50")
    assert ("Rate", "2.50 per unit") in [tuple(x) for x in card.card["lines"]]
    assert out.status == "committed"
    with engine.connect() as conn:
        row = conn.execute(select(t.tax_rate).where(t.tax_rate.c.name == "OH-BOTTLE")).mappings().one()
        acct = conn.execute(select(m.account).where(
            m.account.c.id == row["liability_account_id"])).mappings().one()
    assert row["kind"] == "purchase" and row["type"] == "fixed" and row["fixed_amount"] == "2.50"
    assert row["rate"] is None and acct["number"] == "2211"


def test_add_refusals_write_nothing(engine):
    approve_write(engine, "add_tax_rate", name="OH-ST-6", rate="6")
    before = count(engine, t.tax_rate), count(engine, m.account)

    def refused(args, code, message):
        with pytest.raises(Refusal) as e:
            approvals.propose(engine, REGISTRY.contracts["add_tax_rate"], args)
        assert e.value.code == code and e.value.message == message
        assert (count(engine, t.tax_rate), count(engine, m.account)) == before

    refused({"name": "oh-st-6", "rate": "6"}, "tax_name_taken", "A tax called oh-st-6 already exists.")
    refused({"name": "OH-ST-101", "rate": "101"}, "tax_rate_bad", "A percent rate is between 0 and 100.")
    refused({"name": "OH-BOTH", "rate": "6", "fixed": "2.50"}, "tax_both_given",
            "A tax is a percent or a fixed amount, not both.")
    refused({"name": "OH-DATES", "rate": "6", "start": "2026-12-31", "end": "2026-01-01"}, "tax_dates_bad",
            "The end date is before the start date.")


def test_change_rate_closes_the_old_version_and_starts_a_new_one(engine):
    approve_write(engine, "add_tax_rate", name="OH-ST-6", rate="6")
    with engine.connect() as conn:
        today = company_ctx(conn).today
    tomorrow = today + timedelta(days=1)
    card, out = approve_write(engine, "change_tax_rate", tax="OH-ST-6", rate="7", start=tomorrow.isoformat())
    assert ("Rate", "6% \u2192 7%") in [tuple(x) for x in card.card["lines"]]
    assert out.status == "committed"
    with engine.connect() as conn:
        rows = [dict(x) for x in conn.execute(select(t.tax_rate)).mappings()]
    assert len(rows) == 2
    old = next(x for x in rows if x["start_date"] is None)
    new = next(x for x in rows if x["start_date"] is not None)
    assert old["rate"] == "6" and old["end_date"] == today
    assert new["rate"] == "7" and new["start_date"] == tomorrow and new["end_date"] is None
    assert new["active"] is True and new["liability_account_id"] == old["liability_account_id"]
    with pytest.raises(Refusal) as e:
        approvals.propose(engine, REGISTRY.contracts["change_tax_rate"],
                          {"tax": "OH-ST-6", "rate": "8", "start": today.isoformat()})
    assert e.value.code == "tax_rate_past"


def test_deactivate_hides_by_default_and_shows_when_asked(engine):
    approve_write(engine, "add_tax_rate", name="OH-ST-6", rate="6")
    _, out = approve_write(engine, "change_tax_rate", tax="OH-ST-6", active=False)
    assert out.status == "committed"
    assert listed(engine).data["rows"] == []
    shown = listed(engine, active=False).data["rows"]
    assert [row["name"] for row in shown] == ["OH-ST-6"] and shown[0]["active"] is False


def test_customer_exemption_upserts_one_row_and_unknown_refuses(engine):
    card, out = approve_write(engine, "set_customer_tax_exempt", customer="Hooli", exempt=True)
    assert card.card["title"] == "Set a customer's tax exemption"
    assert ("Exempt", "exempt") in [tuple(x) for x in card.card["lines"]]
    assert out.status == "committed"
    with engine.connect() as conn:
        cust = conn.execute(select(m.party).where(m.party.c.name == "Hooli")).mappings().one()
        row = conn.execute(select(t.tax_exempt_party).where(
            t.tax_exempt_party.c.customer_id == cust["id"])).mappings().one()
        assert row["exempt"] is True
    card, out = approve_write(engine, "set_customer_tax_exempt", customer="Hooli", exempt=False)
    assert card.card["title"] == "Set a customer's tax exemption"
    assert out.status == "committed"
    with engine.connect() as conn:
        rows = conn.execute(select(t.tax_exempt_party)).mappings().all()
    assert len(rows) == 1 and rows[0]["exempt"] is False
    with pytest.raises(Refusal) as e:
        approvals.propose(engine, REGISTRY.contracts["set_customer_tax_exempt"],
                          {"customer": "ABC", "exempt": True})
    assert e.value.code == "customer_unknown"
