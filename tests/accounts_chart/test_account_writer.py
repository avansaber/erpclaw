"""The chart's inserts go through core's one account writer.

`add_account`, the chart file and the bulk insert another app calls keep their own plans and words; the
writer behind them checks each row again, so a batch that plans one one-holder role twice refuses at its
second row and inserts nothing.
"""
from __future__ import annotations

from sqlalchemy import select

from conftest import file_books

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company

from move_in_support import hold_csv
from service_plugins import install
from tests.chart_file import caller_plugin

CHART = ("number,name,root,role,group,parent,frozen\n"
         "1500,Equipment,asset,,false,1000,false\n"
         "1590,Old Depreciation,asset,accumulated_depreciation,false,1000,true\n")


def _accounts(engine) -> dict[str, dict]:
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(select(m.account)).mappings()]
    by_id = {row["id"]: row for row in rows}
    return {row["number"]: {**row, "parent": by_id[row["parent_id"]]["number"] if row["parent_id"] else None}
            for row in rows}


def _posted(engine, owner, action, fields):
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def test_insert_accounts_refuses_a_second_holder_in_one_batch(engine, monkeypatch):
    """Test 10: two rows of one batch holding a one-holder role refuse at the second row, and neither lands."""
    engine = file_books(engine)
    cid = create_company(engine, "Batch Roles Co")
    install(monkeypatch, engine, caller_plugin.plugin())
    with engine.begin() as conn:  # the books' one payable account is archived, so the role is free
        conn.execute(m.account.update().where(m.account.c.company_id == cid, m.account.c.number == "2100")
                     .values(frozen=True))
    card = approvals.propose(engine, REGISTRY.contracts["chart_insert_run"], {"rows": [
        {"number": "2110", "name": "Trade Payables", "parent": "2000", "role": "payable"},
        {"number": "2120", "name": "Other Payables", "parent": "2000", "role": "payable"}]}, company_id=cid)
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "refused", (out.status, out.text)
    assert out.data["code"] == "several_payable_accounts"
    assert out.text == ("Nothing was saved: 2110 Trade Payables already holds the accounts payable role, "
                        "and only one account may hold it.")
    with engine.connect() as conn:
        assert conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == cid, m.account.c.number.in_(["2110", "2120"]))).first() is None


def test_the_existing_ways_in_still_work(base_books):
    """Test 11 (guard): `add_account`, a chart file in add mode with a frozen role row, and the payments
    setup's four accounts each land as they did, now through the writer."""
    engine = base_books
    owner = door.person(engine)
    done = _posted(engine, owner, "add_account", {"name": "Fuel", "parent": "Expenses"})
    assert done["text"] == "Added 6010 Fuel."
    fuel = _accounts(engine)["6010"]
    assert (fuel["parent"], fuel["root_type"], fuel["account_type"], fuel["normal_side"], fuel["is_group"],
            fuel["frozen"]) == ("6000", "expense", None, "debit", False, False)

    hold_csv(engine, "owner", "chart.csv", CHART.encode())
    done = _posted(engine, owner, "import_chart", {"file": "chart.csv", "mode": "add"})
    assert done["data"]["accounts"] == 2
    books = _accounts(engine)
    assert (books["1500"]["parent"], books["1500"]["account_type"], books["1500"]["frozen"]) == ("1000", None, False)
    old = books["1590"]
    assert (old["parent"], old["account_type"], old["normal_side"], old["frozen"]) == (
        "1000", "accumulated_depreciation", "credit", True)

    _posted(engine, owner, "set_up_payments", {})
    books = _accounts(engine)
    made = {number: (books[number]["name"], books[number]["parent"], books[number]["account_type"],
                     books[number]["normal_side"], books[number]["frozen"])
            for number in ("1195", "1196", "6310", "6320")}
    assert made == {
        "1195": ("Stripe Clearing", "1000", "provider_clearing", "debit", False),
        "1196": ("PayPal Clearing", "1000", "provider_clearing", "debit", False),
        "6310": ("Provider Fees", "6000", "provider_fees", "debit", False),
        "6320": ("Chargebacks", "6000", "provider_chargebacks", "debit", False)}
