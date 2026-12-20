"""The chart file services: the three-row add, every refusal in its order, and replace."""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import REGISTRY, call_service
from conftest import file_books

from erpclaw_core.setup import create_company

import caller_plugin
from service_plugins import install, register

CALLER = caller_plugin.NAME

THREE = [
    {"row": 2, "number": "1500", "name": "Equipment", "root": "asset", "role": None,
     "group": False, "parent": "1000", "frozen": False},
    {"row": 3, "number": "1510", "name": "Furniture", "root": "asset", "role": None,
     "group": False, "parent": "1000", "frozen": False},
    {"row": 4, "number": "2500", "name": "Bank Loan", "root": "liability", "role": None,
     "group": False, "parent": "2000", "frozen": False},
]


def row(line, number, name, root, role=None, group=False, parent=None, frozen=False):
    return {"row": line, "number": number, "name": name, "root": root, "role": role,
            "group": group, "parent": parent, "frozen": frozen}


@pytest.fixture
def company(engine):
    engine = file_books(engine)
    return create_company(engine, f"Chart file co {new_id()[:8]}")


def preview(engine, cid, mode, rows):
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=cid)
        return call_service(ctx, CALLER, "chart.preview_chart_file", {"mode": mode, "rows": rows})


def load(engine, cid, mode, rows):
    card = approvals.propose(engine, REGISTRY.contracts["chart_file_load"],
                             {"mode": mode, "rows": rows}, company_id=cid)
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    return out


def count(engine, cid):
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.account).where(
            m.account.c.company_id == cid)).scalar_one()


def account(engine, cid, number):
    with engine.connect() as conn:
        return dict(conn.execute(select(m.account).where(
            m.account.c.company_id == cid, m.account.c.number == number)).mappings().one())


def _post_one(engine, cid):
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=cid)
        debit = ledger.account_by_number(ctx, "6300")["id"]
        credit = ledger.account_by_number(ctx, "1100")["id"]
        ledger.post(ctx, date(2026, 10, 26), "journal", f"j-{new_id()[:8]}",
                    [ledger.Line(debit, debit=Decimal("10.00")),
                     ledger.Line(credit, credit=Decimal("10.00"))])


def _export_rows(engine, cid):
    with engine.connect() as conn:
        rows = conn.execute(select(m.account).where(
            m.account.c.company_id == cid).order_by(m.account.c.number)).mappings().all()
    numbers = {entry["id"]: entry["number"] for entry in rows}
    out = []
    for pos, entry in enumerate(rows, start=2):
        out.append({"row": pos, "number": entry["number"], "name": entry["name"],
                    "root": entry["root_type"], "role": entry["account_type"],
                    "group": entry["is_group"],
                    "parent": numbers.get(entry["parent_id"]) if entry["parent_id"] else None,
                    "frozen": entry["frozen"]})
    return out


def test_add_three_rows(engine, company, monkeypatch):
    cid, before = company, count(engine, company)
    register(monkeypatch, caller_plugin.plugin())
    out = preview(engine, cid, "add", THREE)
    assert (out["added"], out["groups"], out["leaves"], out["kept"]) == (3, 0, 3, 0)
    assert out["lines"] == ["1500 Equipment under 1000 Assets",
                            "1510 Furniture under 1000 Assets",
                            "2500 Bank Loan under 2000 Liabilities"]
    assert ["company", cid] in out["read_set"]
    install(monkeypatch, engine, caller_plugin.plugin())
    load(engine, cid, "add", THREE)
    assert count(engine, cid) == before + 3
    for number, parent, side in (("1500", "1000", "debit"), ("1510", "1000", "debit"),
                                 ("2500", "2000", "credit")):
        got = account(engine, cid, number)
        assert got["parent_id"] == account(engine, cid, parent)["id"]
        assert got["normal_side"] == side
        assert got["is_group"] is False and got["frozen"] is False
    with engine.connect() as conn:
        audits = conn.execute(select(m.audit_log).where(
            m.audit_log.c.company_id == cid, m.audit_log.c.action == "import_chart")).mappings().all()
    assert len(audits) == 1
    assert json.loads(audits[0]["detail"]) == {"added": 3, "groups": 0, "kept": 0, "leaves": 3,
                                               "mode": "add"}


def test_replace_with_a_posting_refuses_first(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    _post_one(engine, company)
    with pytest.raises(Refusal) as err:
        preview(engine, company, "replace", THREE)
    assert err.value.code == "chart_replace_with_postings"
    assert err.value.message == "Postings exist; replace needs empty books. Use add mode."
    assert count(engine, company) == count(engine, company)


def test_row_without_a_name(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", [row(4, "1520", "", "asset", parent="1000")])
    assert err.value.code == "chart_no_name"
    assert err.value.message == "Row 4 names no account."


def test_number_twice_in_one_file(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    rows = [row(2, "1520", "First Machine", "asset", parent="1000"),
            row(3, "1520", "Second Machine", "asset", parent="1000")]
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", rows)
    assert err.value.code == "chart_duplicate"
    assert "Row 3" in err.value.message and "1520" in err.value.message


def test_name_twice_under_one_parent(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    rows = [row(2, "1520", "Machine", "asset", parent="1000"),
            row(3, "1530", "  machine ", "asset", parent="1000")]
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", rows)
    assert err.value.code == "chart_duplicate"
    assert "Row 3" in err.value.message


def test_same_name_under_two_parents_passes(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    rows = [row(2, "1520", "Spares", "asset", parent="1000"),
            row(3, "2520", "Spares", "liability", parent="2000")]
    out = preview(engine, company, "add", rows)
    assert out["added"] == 2


def test_unknown_parent(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", [row(2, "1520", "Orphan Machine", "asset", parent="9999")])
    assert err.value.code == "chart_parent_missing"
    assert err.value.message == "Row 2: parent 9999 is not in the books or the file."


def test_parent_under_a_parent_of_the_file(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    rows = [row(2, "1520", "Shop", "asset", group=True, parent="1000"),
            row(3, "1521", "Lathe", "asset", parent="1520")]
    out = preview(engine, company, "add", rows)
    assert (out["added"], out["groups"], out["leaves"]) == (2, 1, 1)


def test_parent_that_is_not_a_group(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", [row(2, "1520", "Lathe", "asset", parent="1100")])
    assert err.value.code == "parent_not_group"
    assert err.value.message.startswith("Row 2: ")
    assert "1100 Bank is not a group" in err.value.message


def test_row_whose_root_is_not_its_parent(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", [row(2, "1520", "Lathe", "liability", parent="1000")])
    assert err.value.code == "account_root_mismatch"
    assert err.value.message == "Row 2: liability is not the root of 1000."


def test_parents_that_loop(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    rows = [row(2, "1520", "Shop A", "asset", group=True, parent="1530"),
            row(3, "1530", "Shop B", "asset", group=True, parent="1520")]
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", rows)
    assert err.value.code == "chart_cycle"
    assert err.value.message == "The parents loop back on themselves at 1520 Shop A."


def test_row_that_is_its_own_parent(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", [row(2, "1520", "Shop", "asset", group=True, parent="1520")])
    assert err.value.code == "chart_cycle"


def test_top_row_that_is_not_a_group(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", [row(2, "1520", "Top Leaf", "asset")])
    assert err.value.code == "chart_roots"
    assert err.value.message.startswith("Row 2: ")


def test_replace_without_a_top_group_for_each_root(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    with pytest.raises(Refusal) as err:
        preview(engine, company, "replace", THREE)
    assert err.value.code == "chart_roots"
    assert err.value.message == "Add a top account for: asset, liability, equity, income, expense."


def test_unknown_role(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", [row(2, "1520", "Lathe", "asset", role="nope", parent="1000")])
    assert err.value.code == "chart_role"
    assert err.value.message == "Row 2: role nope is unknown."


def test_role_on_a_group(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add",
                [row(2, "1520", "Shop", "asset", role="bank", group=True, parent="1000")])
    assert err.value.code == "chart_role"


def test_role_under_the_wrong_root(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add",
                [row(2, "2520", "Stores", "liability", role="stock", parent="2000")])
    assert err.value.code == "chart_role"


def test_role_held_twice_in_one_file(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    rows = [row(2, "6510", "Depreciation One", "expense", role="depreciation", parent="6000"),
            row(3, "6520", "Depreciation Two", "expense", role="depreciation", parent="6000")]
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", rows)
    assert err.value.code == "chart_role"
    assert "Row 3" in err.value.message and "depreciation" in err.value.message
    assert "6510 Depreciation One" in err.value.message


def test_a_role_many_may_hold_twice_in_one_file_passes(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    rows = [row(2, "1520", "Till One", "asset", role="cash", parent="1000"),
            row(3, "1530", "Till Two", "asset", role="cash", parent="1000")]
    assert preview(engine, company, "add", rows)["added"] == 2


def test_role_already_held_by_the_books(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add",
                [row(2, "1520", "Trade Debtors", "asset", role="receivable", parent="1000")])
    assert err.value.code == "chart_role"
    assert "Row 2" in err.value.message and "1200 Accounts Receivable" in err.value.message


def test_role_many_may_hold_passes(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    out = preview(engine, company, "add",
                  [row(2, "1520", "Savings", "asset", role="bank", parent="1000")])
    assert out["added"] == 1
    install(monkeypatch, engine, caller_plugin.plugin())
    load(engine, company, "add", [row(2, "1520", "Savings", "asset", role="bank", parent="1000")])
    assert account(engine, company, "1520")["account_type"] == "bank"


def test_number_the_books_hold(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", [row(2, "1100", "Spare Bank", "asset", parent="1000")])
    assert err.value.code == "account_number_used"
    assert err.value.message == "Row 2: number 1100 is already used by Bank."


def test_name_the_books_hold_under_the_same_parent(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", [row(2, "1520", "Bank", "asset", parent="1000")])
    assert err.value.code == "account_exists"
    assert err.value.message.startswith("Row 2: ")


def test_duplicate_wins_over_a_later_unknown_parent(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    rows = [row(2, "1520", "Orphan", "asset", parent="9999"),
            row(3, "1520", "Second", "asset", parent="1000")]
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", rows)
    assert err.value.code == "chart_duplicate"


def test_missing_name_wins_over_an_earlier_duplicate(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    rows = [row(2, "1520", "First", "asset", parent="1000"),
            row(3, "1520", "Second", "asset", parent="1000"),
            row(4, "1530", "", "asset", parent="1000")]
    with pytest.raises(Refusal) as err:
        preview(engine, company, "add", rows)
    assert err.value.code == "chart_no_name"
    assert "Row 4" in err.value.message


def test_replace_with_the_books_own_export_adds_nothing(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    filed = _export_rows(engine, company)
    before = count(engine, company)
    out = preview(engine, company, "replace", filed)
    assert out["added"] == 0 and out["kept"] == before
    assert out["lines"] == []
    assert ["posting_chain_head", company] in out["read_set"]
    install(monkeypatch, engine, caller_plugin.plugin())
    load(engine, company, "replace", filed)
    assert count(engine, company) == before
    assert _export_rows(engine, company) == filed


def test_replace_with_one_changed_name(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    filed = _export_rows(engine, company)
    pos = next(i for i, entry in enumerate(filed) if entry["number"] == "1100")
    filed[pos] = {**filed[pos], "name": "Bank Account"}
    with pytest.raises(Refusal) as err:
        preview(engine, company, "replace", filed)
    assert err.value.code == "chart_replace_keeps"
    assert err.value.message == (f"Row {pos + 2}: 1100 is Bank in the books, not Bank Account; replace keeps "
                                 "every account as it is, so write the row as the books hold it.")
    filed[pos] = {**filed[pos], "name": "Bank"}
    preview(engine, company, "replace", filed)


def test_replace_with_one_missing_account(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    filed = [entry for entry in _export_rows(engine, company) if entry["number"] != "6300"]
    with pytest.raises(Refusal) as err:
        preview(engine, company, "replace", filed)
    assert err.value.code == "chart_replace_keeps"
    assert err.value.message == ("6300 Office Supplies is in the books and not in the file; "
                                 "replace keeps every account, so add its row to the file.")


def test_replace_adds_the_files_new_rows(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    filed = _export_rows(engine, company)
    last = max(entry["row"] for entry in filed)
    filed = filed + [row(last + 1, "1520", "Lathe", "asset", parent="1000")]
    out = preview(engine, company, "replace", filed)
    assert (out["added"], out["groups"], out["leaves"]) == (1, 0, 1)
    assert out["kept"] == count(engine, company)
    install(monkeypatch, engine, caller_plugin.plugin())
    load(engine, company, "replace", filed)
    assert account(engine, company, "1520")["name"] == "Lathe"


def test_write_outside_a_commit_refuses(engine, company, monkeypatch):
    register(monkeypatch, caller_plugin.plugin())
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=company)
        with pytest.raises(Refusal) as err:
            call_service(ctx, CALLER, "chart.write_chart_file", {"mode": "add", "rows": THREE})
    assert err.value.code == "service_outside_commit"
