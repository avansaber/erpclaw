"""Payroll import: a mapped run posts as given once, repeats refuse, a reversal mirrors it, wages count
once through the bank, party accounts cannot be targets, typed lines match the file, and the reader
service keeps the move-in words.
"""
from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from erpclaw_core import administration as admin
from erpclaw_core import approvals, door, files, models as m, principals, uploads
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_payroll_import import tables as pt

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sales_stock"))
import move_in_support  # noqa: E402
from sales_books import Books  # noqa: E402

ROWS = [("GROSS", "6110"), ("ER_TAX", "6120"), ("NET", "2120"), ("FED_WH", "2130"), ("STATE_WH", "2140")]
ADDS = [{"number": "6110", "name": "Salaries and Wages", "parent": "6000"},
        {"number": "6120", "name": "Payroll Taxes", "parent": "6000"},
        {"number": "2120", "name": "Accrued Payroll", "parent": "2000"},
        {"number": "2130", "name": "Federal Withholding Payable", "parent": "2000"},
        {"number": "2140", "name": "State Withholding Payable", "parent": "2000"}]
CSV = ("Code,Debit,Credit\nGROSS,5000.00,\nER_TAX,382.51,\nNET,,3911.37\n"
       "FED_WH,,1121.13\nSTATE_WH,,350.01\n")
TYPED = [{"code": "GROSS", "debit": "5000.00"}, {"code": "ER_TAX", "debit": "382.51"},
         {"code": "NET", "credit": "3911.37"}, {"code": "FED_WH", "credit": "1121.13"},
         {"code": "STATE_WH", "credit": "350.01"}]


def _books(engine) -> Books:
    b = Books(engine, "Payroll Import Co")
    b.warehouse("Main Warehouse", b.stock_account("1310", "Stock"), default=True)
    return b


def _map(b: Books, adds=None) -> None:
    _, out = b.run("set_payroll_map", provider="Acme Payroll",
                   rows=[{"code": code, "account": account, "net_pay": code == "NET"}
                         for code, account in ROWS],
                   add_accounts=adds or [])
    assert out.status == "committed", out.text


def _file(b: Books, name="payroll.csv", text=CSV) -> None:
    def _hold() -> None:
        with b.engine.begin() as conn:
            uploads.hold(company_ctx(conn, company_id=b.company), "owner", name, text.encode())

    try:
        _hold()
        return
    except Refusal as exc:
        if exc.code != "file_type_refused":
            raise
    move_in_support._widen_hold_check(b.engine)
    prepared = files.prepare_file

    def _with_csv(body, *args, **kwargs):
        try:
            return prepared(body, *args, **kwargs)
        except Refusal as exc:
            if exc.code != "file_type_refused" or not move_in_support._looks_csv(bytes(body)):
                raise
            return "text/csv", bytes(body)

    files.prepare_file = _with_csv
    try:
        _hold()
    finally:
        files.prepare_file = prepared


def _import_fields(**over):
    fields = {"provider": "Acme Payroll", "run_id": "R-0101", "pay_date": "2026-10-15",
              "period_start": "2026-10-01", "period_end": "2026-10-15", "file": "payroll.csv",
              "code_column": "Code", "debit_column": "Debit", "credit_column": "Credit"}
    fields.update(over)
    return fields


def _posting_lines(b: Books, number: str) -> list[dict]:
    with b.engine.connect() as conn:
        return [dict(r) for r in conn.execute(
            select(m.account.c.number, m.ledger_entry.c.functional_debit,
                   m.ledger_entry.c.functional_credit)
            .join(m.ledger_entry, m.ledger_entry.c.account_id == m.account.c.id)
            .join(m.posting, m.posting.c.id == m.ledger_entry.c.posting_id)
            .join(pt.pay_run, pt.pay_run.c.posting_id == m.posting.c.id)
            .where(pt.pay_run.c.company_id == b.company, pt.pay_run.c.number == number)
            .order_by(m.ledger_entry.c.line_no)).mappings()]


def _runs(b: Books) -> list[dict]:
    with b.engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(pt.pay_run).where(
            pt.pay_run.c.company_id == b.company)).mappings()]


def _counts(b: Books) -> dict:
    with b.engine.connect() as conn:
        return {
            "postings": conn.execute(select(func.count()).select_from(m.posting).where(
                m.posting.c.company_id == b.company, m.posting.c.voucher_type == "payroll_run")).scalar(),
            "refs": conn.execute(select(func.count()).select_from(m.external_ref).where(
                m.external_ref.c.company_id == b.company)).scalar(),
            "staged": conn.execute(select(func.count()).select_from(m.sync_journal).where(
                m.sync_journal.c.company_id == b.company)).scalar(),
        }


def _import(b: Books, engine, **over):
    card = approvals.propose(b.engine, REGISTRY.contracts["import_pay_run"], _import_fields(**over),
                             company_id=b.company)
    assert card.status == "card", card.text
    return card


def test_a_mapped_run_posts_as_given(engine):
    b = _books(engine)
    _file(b)
    _map(b, adds=ADDS)
    card = _import(b, engine)
    text = " ".join(t for _label, t in card.card["lines"])
    assert "5,382.51" in text
    # the map marks NET as the net pay code, so the card names its clearing account
    assert ("When the provider's bank debit comes in, enter it against 2120 Accrued Payroll, "
            "so wages count once.") in text
    made = approvals.approve(b.engine, card.approval_id, card.digest)
    assert made.status == "committed", made.text
    assert made.data["number"] == "PR-2026-00001"
    lines = _posting_lines(b, "PR-2026-00001")
    assert [(r["number"], str(r["functional_debit"]), str(r["functional_credit"])) for r in lines] == [
        ("6110", "5000.00", "0.00"), ("6120", "382.51", "0.00"), ("2120", "0.00", "3911.37"),
        ("2130", "0.00", "1121.13"), ("2140", "0.00", "350.01")]
    with b.engine.connect() as conn:
        refs = conn.execute(select(m.external_ref).where(
            m.external_ref.c.company_id == b.company)).mappings().all()
        assert [(r["external_system"], r["object_type"], r["external_id"]) for r in refs] == [
            ("Acme Payroll", "payroll_run", "R-0101")]
        staged = conn.execute(select(m.sync_journal).where(
            m.sync_journal.c.company_id == b.company)).mappings().all()
        assert len(staged) == 1 and staged[0]["status"] == "staged"
        assert staged[0]["payload_digest"] == _runs(b)[0]["digest"]
        ctx = b.ctx(conn)
        listed = REGISTRY.contracts["list_pay_runs"].run(
            ctx, REGISTRY.contracts["list_pay_runs"].input_model())
        assert [r["number"] for r in listed.data["runs"]] == ["PR-2026-00001"]
        got = REGISTRY.contracts["get_pay_run"].run(
            ctx, REGISTRY.contracts["get_pay_run"].input_model(run="PR-2026-00001"))
        assert got.data["map_version"] == 1 and got.data["posting_seq"] is not None
        shown_map = REGISTRY.contracts["list_payroll_map"].run(
            ctx, REGISTRY.contracts["list_payroll_map"].input_model(provider="Acme Payroll"))
        assert {r["code"]: r["net_pay"] for r in shown_map.data["rows"]} == {
            "ER_TAX": False, "FED_WH": False, "GROSS": False, "NET": True, "STATE_WH": False}
        numbers = call_service(ctx, "transactions", "payroll_import.voucher_numbers",
                               {"pairs": [{"voucher_type": "payroll_run",
                                           "voucher_id": _runs(b)[0]["id"]}]})
        assert numbers["numbers"][0]["number"] == "PR-2026-00001"
        by_number = call_service(ctx, "transactions", "payroll_import.voucher_numbers",
                                 {"number": "PR-2026-00001"})
        assert by_number["numbers"] == []
        assert by_number["posting"] == {"voucher_type": "payroll_run",
                                        "voucher_id": _runs(b)[0]["id"]}
        missing = call_service(ctx, "transactions", "payroll_import.voucher_numbers",
                               {"number": "PR-2026-99999"})
        assert missing["posting"] is None
        from erpclaw_core.integration import system_of_record

        assert system_of_record(ctx, "payroll") == ("external", "Acme Payroll")
        listed_tx = REGISTRY.contracts["list_transactions"].run(
            ctx, REGISTRY.contracts["list_transactions"].input_model(
                account="6110",
                period={"kind": "from_to", "start": "2026-10-01", "end": "2026-10-31"}))
        assert "PR-2026-00001" in listed_tx.text


def test_an_unmapped_code_is_named(engine):
    b = _books(engine)
    _map(b, adds=ADDS)
    _file(b, text=CSV + "BONUS,10.00,\nDIMES,,10.00\n")
    with pytest.raises(Refusal) as caught:
        _import(b, engine, run_id="R-0202")
    assert caught.value.code == "pay_unmapped"
    assert caught.value.args[0] == ("Codes BONUS, DIMES are not in the Acme Payroll map; "
                                    "add them with set_payroll_map first.")
    assert _runs(b) == []


def test_an_unbalanced_run_is_refused(engine):
    b = _books(engine)
    _map(b, adds=ADDS)
    _file(b, text=CSV.replace("382.51", "382.52"))
    with pytest.raises(Refusal) as caught:
        _import(b, engine, run_id="R-0303")
    assert caught.value.code == "pay_not_balanced"
    assert "5382.52" in caught.value.args[0] and "5382.51" in caught.value.args[0]
    _file(b, name="bad.csv", text="Code,Debit,Credit\nGROSS,1.00,1.00\n")
    with pytest.raises(Refusal) as caught_line:
        _import(b, engine, run_id="R-0304", file="bad.csv")
    assert caught_line.value.code == "pay_bad_line"
    assert caught_line.value.args[0] == "Line 2 needs a debit or a credit."
    _file(b, name="zero.csv", text="Code,Debit,Credit\nGROSS,0.00,\nNET,,0.00\n")
    with pytest.raises(Refusal) as caught_zero:
        _import(b, engine, run_id="R-0305", file="zero.csv")
    assert caught_zero.value.code == "pay_bad_line"
    assert caught_zero.value.args[0] == "Line 2 needs a debit or a credit."
    assert _runs(b) == []


def test_a_run_imports_once(engine):
    b = _books(engine)
    _file(b)
    _map(b, adds=ADDS)
    card = _import(b, engine)
    made = approvals.approve(b.engine, card.approval_id, card.digest)
    assert made.status == "committed", made.text
    with pytest.raises(Refusal) as caught:
        _import(b, engine)
    assert caught.value.code == "pay_run_exists"
    assert caught.value.args[0] == ("Acme Payroll run R-0101 is already imported as PR-2026-00001; "
                                    "nothing was changed.")
    _file(b, text=CSV.replace("5000.00", "5001.00"))
    with pytest.raises(Refusal) as caught_changed:
        _import(b, engine)
    assert caught_changed.value.code == "pay_run_changed"
    with b.engine.connect() as conn:
        today = b.ctx(conn).today
    assert f"was imported on {today.isoformat()} with other figures" in caught_changed.value.args[0]
    assert len(_runs(b)) == 1
    assert _counts(b) == {"postings": 1, "refs": 1, "staged": 1}
    # replaying the approved card key returns the saved result
    replay = approvals.approve(b.engine, card.approval_id, card.digest)
    assert replay.data["number"] == "PR-2026-00001"
    assert len(_runs(b)) == 1
    assert _counts(b) == {"postings": 1, "refs": 1, "staged": 1}


def test_reverse_then_a_corrected_run(engine):
    b = _books(engine)
    _file(b)
    _map(b, adds=ADDS)
    card = _import(b, engine)
    approvals.approve(b.engine, card.approval_id, card.digest)
    rev_card = approvals.propose(b.engine, REGISTRY.contracts["reverse_pay_run"],
                                 {"run": "PR-2026-00001"}, company_id=b.company)
    assert rev_card.status == "card", rev_card.text
    reversed_out = approvals.approve(b.engine, rev_card.approval_id, rev_card.digest)
    assert reversed_out.status == "committed", reversed_out.text
    run = _runs(b)[0]
    assert run["status"] == "reversed"
    assert run["reversal_posting_id"] == reversed_out.data["reversal_posting_id"]
    with b.engine.connect() as conn:
        mirror_head = conn.execute(select(m.posting.c.posting_date).where(
            m.posting.c.id == run["reversal_posting_id"])).scalar()
        mirror = [dict(r) for r in conn.execute(
            select(m.account.c.number, m.ledger_entry.c.functional_debit,
                   m.ledger_entry.c.functional_credit)
            .join(m.ledger_entry, m.ledger_entry.c.account_id == m.account.c.id)
            .where(m.ledger_entry.c.posting_id == run["reversal_posting_id"])
            .order_by(m.ledger_entry.c.line_no)).mappings()]
    assert mirror_head.isoformat() == reversed_out.data["date"]
    assert [(r["number"], str(r["functional_debit"]), str(r["functional_credit"])) for r in mirror] == [
        ("6110", "0.00", "5000.00"), ("6120", "0.00", "382.51"), ("2120", "3911.37", "0.00"),
        ("2130", "1121.13", "0.00"), ("2140", "350.01", "0.00")]
    # the original provider run id stays taken after reversal
    with pytest.raises(Refusal) as caught_same:
        _import(b, engine)
    assert caught_same.value.code == "pay_run_exists"
    replay = approvals.approve(b.engine, rev_card.approval_id, rev_card.digest)
    assert replay.status == "committed" and _runs(b)[0]["status"] == "reversed"
    with pytest.raises(Refusal) as caught:
        approvals.propose(b.engine, REGISTRY.contracts["reverse_pay_run"],
                          {"run": "PR-2026-00001"}, company_id=b.company)
    assert caught.value.code == "pay_run_reversed"
    assert caught.value.args[0] == "PR-2026-00001 is already reversed."
    _file(b, name="corrected.csv", text=CSV.replace("5000.00", "5001.00").replace("3911.37", "3912.37"))
    corrected = _import(b, engine, run_id="R-0101-B", file="corrected.csv")
    made = approvals.approve(b.engine, corrected.approval_id, corrected.digest)
    assert made.status == "committed" and made.data["number"] == "PR-2026-00002", made.text


def test_wages_count_once_through_the_bank(engine):
    b = _books(engine)
    _file(b)
    _map(b, adds=ADDS)
    card = _import(b, engine)
    assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"
    statement = approvals.propose(b.engine, REGISTRY.contracts["import_statement"],
                                  {"account": "1100", "file_name": "bank.csv",
                                   "content": ("date,amount,description,reference\n"
                                               "2026-10-16,-3911.37,Acme Payroll,R-0101\n")},
                                  company_id=b.company)
    assert statement.status == "card", statement.text
    assert approvals.approve(b.engine, statement.approval_id, statement.digest).status == "committed"
    posted = approvals.propose(b.engine, REGISTRY.contracts["post_line_entry"],
                               {"account": "1100", "statement": "bank.csv", "line_no": 1,
                                "entry_kind": "expense", "to_account": "2120"},
                               company_id=b.company)
    assert posted.status == "card", posted.text
    assert approvals.approve(b.engine, posted.approval_id, posted.digest).status == "committed"
    with b.engine.connect() as conn:
        rows = conn.execute(
            select(m.account.c.number, m.ledger_entry.c.functional_debit,
                   m.ledger_entry.c.functional_credit)
            .join(m.ledger_entry, m.ledger_entry.c.account_id == m.account.c.id)
            .where(m.account.c.company_id == b.company,
                   m.account.c.number.in_(["2120", "6110"]))).all()
    balances: dict[str, Decimal] = {}
    for number, debit, credit in rows:
        balances[number] = (balances.get(number, Decimal(0)) + Decimal(str(debit))
                            - Decimal(str(credit)))
    assert balances["2120"] == Decimal("0.00")
    assert balances["6110"] == Decimal("5000.00")
    with b.engine.connect() as conn:
        contract = REGISTRY.contracts["get_report"]
        report = contract.run(b.ctx(conn), contract.input_model(
            report="profit_and_loss", period={"kind": "from_to", "start": "2026-10-01", "end": "2026-10-31"}))
    assert report.data["expense_total"] == "5382.51"  # wages and payroll taxes, once


def test_a_party_account_cannot_be_a_target(engine):
    b = _books(engine)
    with pytest.raises(Refusal) as caught:
        approvals.propose(b.engine, REGISTRY.contracts["set_payroll_map"],
                          {"provider": "Acme Payroll",
                           "rows": [{"code": "NET", "account": "2100"}]}, company_id=b.company)
    assert caught.value.code == "pay_party_account"
    assert caught.value.args[0] == ("2100 Accounts Payable holds what customers or suppliers owe; "
                                    "map the code to another account.")
    with pytest.raises(Refusal) as caught_twice:
        approvals.propose(b.engine, REGISTRY.contracts["set_payroll_map"],
                          {"provider": "Acme Payroll",
                           "rows": [{"code": "GROSS", "account": "6100"},
                                    {"code": "GROSS", "account": "6100"}]}, company_id=b.company)
    assert caught_twice.value.code == "pay_code_twice"
    assert caught_twice.value.args[0] == "Code GROSS is in the map twice."
    with pytest.raises(Refusal) as caught_marked_twice:
        approvals.propose(b.engine, REGISTRY.contracts["set_payroll_map"],
                          {"provider": "Acme Payroll",
                           "rows": [{"code": "NET", "account": "2120", "net_pay": True},
                                    {"code": "OTHER", "account": "2120", "net_pay": True}]},
                          company_id=b.company)
    assert caught_marked_twice.value.code == "pay_net_pay_twice"
    assert caught_marked_twice.value.args[0] == "Only one code can be marked as net pay in a map."
    with pytest.raises(Refusal) as caught_not_liability:
        approvals.propose(b.engine, REGISTRY.contracts["set_payroll_map"],
                          {"provider": "Acme Payroll",
                           "rows": [{"code": "NET", "account": "6100", "net_pay": True}]},
                          company_id=b.company)
    assert caught_not_liability.value.code == "pay_net_pay_account"
    assert caught_not_liability.value.args[0] == ("6100 Rent is not a liability; mark the net pay "
                                                  "code to the clearing liability.")


def test_a_map_row_by_name_and_a_group_or_frozen_target(engine):
    b = _books(engine)
    _, out = b.run("set_payroll_map", provider="Acme Payroll",
                   rows=[{"code": "GROSS", "account": "Rent"}], add_accounts=[])
    assert out.status == "committed", out.text
    assert out.data["rows"] == [{"code": "GROSS", "account": "6100", "name": "Rent",
                                 "net_pay": False}]
    with pytest.raises(Refusal) as caught_group:
        approvals.propose(b.engine, REGISTRY.contracts["set_payroll_map"],
                          {"provider": "Acme Payroll",
                           "rows": [{"code": "GROSS", "account": "6000"}]}, company_id=b.company)
    assert caught_group.value.code == "pay_group_account"
    assert caught_group.value.args[0] == ("6000 Expenses is a group; map the code to one of "
                                          "the accounts under it.")
    with b.engine.begin() as conn:
        conn.execute(update(m.account).where(
            m.account.c.company_id == b.company,
            m.account.c.number == "6100").values(frozen=True))
    with pytest.raises(Refusal) as caught_frozen:
        approvals.propose(b.engine, REGISTRY.contracts["set_payroll_map"],
                          {"provider": "Acme Payroll",
                           "rows": [{"code": "GROSS", "account": "6100"}]}, company_id=b.company)
    assert caught_frozen.value.code == "frozen_account"
    assert caught_frozen.value.args[0] == "6100 Rent is frozen."


def test_typed_lines_and_the_versioned_map(engine):
    b = _books(engine)
    _map(b, adds=ADDS)
    fields = _import_fields(run_id="R-0404", file=None, code_column=None, debit_column=None,
                            credit_column=None, lines=TYPED)
    card = approvals.propose(b.engine, REGISTRY.contracts["import_pay_run"], fields,
                             company_id=b.company)
    assert card.status == "card", card.text
    made = approvals.approve(b.engine, card.approval_id, card.digest)
    assert made.status == "committed" and made.data["total"] == "5382.51", made.text
    typed = _posting_lines(b, made.data["number"])
    assert [(r["number"], str(r["functional_debit"]), str(r["functional_credit"])) for r in typed] == [
        ("6110", "5000.00", "0.00"), ("6120", "382.51", "0.00"), ("2120", "0.00", "3911.37"),
        ("2130", "0.00", "1121.13"), ("2140", "0.00", "350.01")]
    # version 2 adds one leaf and maps two codes to it
    map_card = approvals.propose(b.engine, REGISTRY.contracts["set_payroll_map"],
                                 {"provider": "Acme Payroll",
                                  "rows": [{"code": "GROSS", "account": "6110"},
                                           {"code": "BONUS", "account": "6130"},
                                           {"code": "EXTRA", "account": "6130"}],
                                  "add_accounts": [{"number": "6130", "name": "Employee Benefits",
                                                    "parent": "6000"}]},
                                 company_id=b.company)
    assert map_card.status == "card", map_card.text
    second = approvals.approve(b.engine, map_card.approval_id, map_card.digest)
    assert second.status == "committed" and second.data["version"] == 2, second.text

    def _map_account_counts():
        with b.engine.connect() as conn:
            return (conn.execute(select(func.count()).select_from(pt.pay_map).where(
                        pt.pay_map.c.company_id == b.company)).scalar(),
                    conn.execute(select(func.count()).select_from(m.account).where(
                        m.account.c.company_id == b.company)).scalar())

    before_replay = _map_account_counts()
    replayed = approvals.approve(b.engine, map_card.approval_id, map_card.digest)
    assert replayed.status == "committed" and replayed.data["version"] == 2
    assert _map_account_counts() == before_replay
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        first = REGISTRY.contracts["get_pay_run"].run(
            ctx, REGISTRY.contracts["get_pay_run"].input_model(run=made.data["number"]))
        assert first.data["map_version"] == 1
        current = REGISTRY.contracts["list_payroll_map"].run(
            ctx, REGISTRY.contracts["list_payroll_map"].input_model(provider="Acme Payroll"))
        assert current.data["version"] == 2
        assert {r["code"] for r in current.data["rows"]} == {"GROSS", "BONUS", "EXTRA"}
        named = REGISTRY.contracts["list_payroll_map"].run(
            ctx, REGISTRY.contracts["list_payroll_map"].input_model(provider="Acme Payroll", version=1))
        assert named.data["version"] == 1 and len(named.data["rows"]) == 5


def test_no_rate_field():
    from erpclaw_payroll_import.contracts.map import (AddAccountRow, ListPayrollMap, MapRow,
                                                      SetPayrollMap)
    from erpclaw_payroll_import.contracts.run import (GetPayRun, ImportPayRun, ListPayRuns,
                                                      ReversePayRun, TypedLine)

    for model in (MapRow, AddAccountRow, SetPayrollMap, ListPayrollMap, ImportPayRun, TypedLine,
                  ListPayRuns, GetPayRun, ReversePayRun):
        for name in model.model_fields:
            assert not any(word in name.lower() for word in ("rate", "person", "employee", "tax")), name
    import erpclaw_payroll_import.contracts.map as map_module
    import erpclaw_payroll_import.contracts.run as run_module

    for module in (map_module, run_module):
        source = Path(module.__file__).read_text()
        assert "compute_tax" not in source
        assert "tax_table" not in source and "TaxTable" not in source


def test_payroll_still_names_no_app():
    from conftest import drop_everything, empty_books

    from erpclaw_core import db, setup

    eng = empty_books()
    try:
        setup.create_company(eng, "Payroll Switch Co")
        db.mark_demo(eng)
        owner = door.person(eng)
        on = door.act(eng, "switch_on_plugin", {"plugin": "payroll_import"}, owner)
        if on["kind"] == "card":
            assert door.approve(eng, on["card_id"], on["digest"], owner)["kind"] == "posted"
        else:
            assert on["code"] == "plugin_already_on", on
        off = door.act(eng, "switch_off_plugin", {"plugin": "payroll_import"}, owner)
        assert off["kind"] == "card", off
        assert door.approve(eng, off["card_id"], off["digest"], owner)["kind"] == "posted"
        refused = door.act(eng, "switch_on_plugin", {"plugin": "payroll"}, owner)
        assert refused["kind"] == "refusal" and refused["code"] == "plugin_unknown"
        with eng.connect() as conn:
            with pytest.raises(Refusal) as caught:
                REGISTRY.contracts["export_books"].run(
                    company_ctx(conn),
                    REGISTRY.contracts["export_books"].input_model(areas=["payroll"]))
        assert caught.value.code == "area_unknown"
    finally:
        drop_everything(eng)
        eng.dispose()


def test_an_account_with_both_sides_posts_both(engine):
    b = _books(engine)
    _map(b, adds=ADDS)
    _, second = b.run("set_payroll_map", provider="Acme Payroll",
                      rows=[{"code": "GROSS", "account": "6110"}, {"code": "FIX", "account": "6110"},
                            {"code": "NET", "account": "2120"}], add_accounts=[])
    assert second.status == "committed", second.text
    typed = [{"code": "GROSS", "debit": "5000.00"}, {"code": "FIX", "credit": "50.00"},
             {"code": "NET", "credit": "4950.00"}]
    card = _import(b, engine, file=None, code_column=None, debit_column=None, credit_column=None,
                   lines=typed)
    text = " ".join(t for _label, t in card.card["lines"])
    assert "debit 5,000.00, credit 50.00" in text
    made = approvals.approve(b.engine, card.approval_id, card.digest)
    assert made.status == "committed", made.text
    assert made.data["total"] == "5000.00"
    lines = _posting_lines(b, made.data["number"])
    assert [(r["number"], str(r["functional_debit"]), str(r["functional_credit"])) for r in lines] == [
        ("6110", "5000.00", "0.00"), ("6110", "0.00", "50.00"), ("2120", "0.00", "4950.00")]
    reverse = approvals.propose(b.engine, REGISTRY.contracts["reverse_pay_run"],
                                {"run": made.data["number"]}, company_id=b.company)
    done = approvals.approve(b.engine, reverse.approval_id, reverse.digest)
    assert done.status == "committed", done.text
    with b.engine.connect() as conn:
        mirror = conn.execute(
            select(m.account.c.number, m.ledger_entry.c.functional_debit,
                   m.ledger_entry.c.functional_credit)
            .join(m.ledger_entry, m.ledger_entry.c.account_id == m.account.c.id)
            .where(m.ledger_entry.c.posting_id == done.data["reversal_posting_id"])
            .order_by(m.ledger_entry.c.line_no)).all()
    assert [(n, str(d), str(c)) for n, d, c in mirror] == [
        ("6110", "0.00", "5000.00"), ("6110", "50.00", "0.00"), ("2120", "4950.00", "0.00")]


def test_the_reader_service_keeps_its_words(engine):
    b = _books(engine)
    big = "Code,Debit,Credit\n" + "".join(f"C{i},1.00,\n" for i in range(501))
    _file(b, name="big.csv", text=big)
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        with pytest.raises(Refusal) as caught:
            call_service(ctx, "payroll_import", "move_in.read_csv", {"file": "big.csv"})
    assert caught.value.code == "import_too_many"
    assert caught.value.args[0] == "That file holds 501 rows. Split it into parts of at most 500 rows."
    _file(b, name="small.csv", text="Code,Debit\nGROSS,1.00\n")
    with b.engine.connect() as conn:
        out = call_service(b.ctx(conn), "payroll_import", "move_in.read_csv", {"file": "small.csv"})
    assert out["header"] == ["Code", "Debit"] and out["delimiter"] == ","
    assert out["rows"] == [{"number": 2, "cells": {"Code": "GROSS", "Debit": "1.00"}}]


def test_the_card_names_only_a_marked_net_pay_account(engine):
    b = _books(engine)
    _, first = b.run("set_payroll_map", provider="Acme Payroll",
                     rows=[{"code": "GROSS", "account": "6110"},
                           {"code": "NET", "account": "2120"}], add_accounts=ADDS)
    assert first.status == "committed", first.text
    typed = [{"code": "GROSS", "debit": "100.00"}, {"code": "NET", "credit": "100.00"}]
    unmarked = _import(b, engine, run_id="R-0901", file=None, code_column=None,
                       debit_column=None, credit_column=None, lines=typed)
    unmarked_text = " ".join(t for _label, t in unmarked.card["lines"])
    # exactly one liability is credited, but the map marks none, so no account is named
    assert "wages count once" not in unmarked_text
    _, second = b.run("set_payroll_map", provider="Acme Payroll",
                      rows=[{"code": "GROSS", "account": "6110"},
                            {"code": "NET", "account": "2120", "net_pay": True}],
                      add_accounts=[])
    assert second.status == "committed", second.text
    marked = _import(b, engine, run_id="R-0902", file=None, code_column=None,
                     debit_column=None, credit_column=None, lines=typed)
    marked_text = " ".join(t for _label, t in marked.card["lines"])
    assert ("When the provider's bank debit comes in, enter it against 2120 Accrued Payroll, "
            "so wages count once.") in marked_text


def test_an_unknown_run_is_named(engine):
    b = _books(engine)
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        with pytest.raises(Refusal) as caught:
            REGISTRY.contracts["get_pay_run"].run(
                ctx, REGISTRY.contracts["get_pay_run"].input_model(run="PR-2026-99999"))
    assert caught.value.code == "pay_unknown_run"
    assert caught.value.args[0] == "There is no pay run PR-2026-99999."
    with pytest.raises(Refusal) as caught_reverse:
        approvals.propose(b.engine, REGISTRY.contracts["reverse_pay_run"],
                          {"run": "PR-2026-99999"}, company_id=b.company)
    assert caught_reverse.value.code == "pay_unknown_run"
    assert caught_reverse.value.args[0] == "There is no pay run PR-2026-99999."


def test_a_bad_amount_is_refused(engine):
    b = _books(engine)
    _map(b, adds=ADDS)
    typed = [{"code": "GROSS", "debit": "candidate"}, {"code": "NET", "credit": "5.00"}]
    with pytest.raises(Refusal) as caught_text:
        _import(b, engine, run_id="R-0911", file=None, code_column=None, debit_column=None,
                credit_column=None, lines=typed)
    assert caught_text.value.code == "pay_bad_amount"
    assert caught_text.value.args[0].startswith("Line 1 is not an amount in ")
    typed[0] = {"code": "GROSS", "debit": "5.005"}
    with pytest.raises(Refusal) as caught_places:
        _import(b, engine, run_id="R-0912", file=None, code_column=None, debit_column=None,
                credit_column=None, lines=typed)
    assert caught_places.value.code == "pay_bad_amount"
    assert caught_places.value.args[0].startswith("Line 1 is not an amount in ")
    assert _runs(b) == []


def test_a_reversal_before_the_pay_date_is_refused(engine):
    b = _books(engine)
    _file(b)
    _map(b, adds=ADDS)
    card = _import(b, engine)
    assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"
    with pytest.raises(Refusal) as caught:
        approvals.propose(b.engine, REGISTRY.contracts["reverse_pay_run"],
                          {"run": "PR-2026-00001", "reversal_date": "2026-10-14"},
                          company_id=b.company)
    assert caught.value.code == "pay_bad_date"
    assert caught.value.args[0] == ("The reversal date 2026-10-14 is before the pay date "
                                    "2026-10-15.")
    assert _runs(b)[0]["status"] == "posted"


def test_list_pay_runs_filters_newest_first(engine):
    b = _books(engine)
    _file(b)
    _map(b, adds=ADDS)
    card = _import(b, engine)
    assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"
    _, beta_map = b.run("set_payroll_map", provider="Beta Payroll",
                        rows=[{"code": "GROSS", "account": "6110"},
                              {"code": "NET", "account": "2120", "net_pay": True}],
                        add_accounts=[])
    assert beta_map.status == "committed", beta_map.text
    beta_typed = [{"code": "GROSS", "debit": "100.00"}, {"code": "NET", "credit": "100.00"}]
    beta = _import(b, engine, provider="Beta Payroll", run_id="R-0202", file=None,
                   code_column=None, debit_column=None, credit_column=None, lines=beta_typed)
    assert approvals.approve(b.engine, beta.approval_id, beta.digest).status == "committed"
    contract = REGISTRY.contracts["list_pay_runs"]

    def listed(**args):
        with b.engine.connect() as conn:
            return [r["number"] for r in contract.run(
                b.ctx(conn), contract.input_model(**args)).data["runs"]]

    assert listed() == ["PR-2026-00002", "PR-2026-00001"]
    assert listed(provider="Acme Payroll") == ["PR-2026-00001"]
    assert listed(provider="Beta Payroll") == ["PR-2026-00002"]
    assert listed(status="posted") == ["PR-2026-00002", "PR-2026-00001"]
    rev_card = approvals.propose(b.engine, REGISTRY.contracts["reverse_pay_run"],
                                 {"run": "PR-2026-00001"}, company_id=b.company)
    assert approvals.approve(b.engine, rev_card.approval_id, rev_card.digest).status == "committed"
    assert listed(status="reversed") == ["PR-2026-00001"]
    assert listed(status="posted") == ["PR-2026-00002"]
    assert listed(provider="Acme Payroll", status="posted") == []


def _typed(b: Books, engine, lines, **over):
    return _import(b, engine, file=None, code_column=None, debit_column=None, credit_column=None,
                   lines=lines, **over)


def _propose_map(b: Books, rows, adds=None, provider="Acme Payroll"):
    return approvals.propose(b.engine, REGISTRY.contracts["set_payroll_map"],
                             {"provider": provider, "rows": rows, "add_accounts": adds or []},
                             company_id=b.company)


def test_a_name_two_accounts_share_is_never_picked(engine):
    b = _books(engine)
    _, first = b.run("set_payroll_map", provider="Acme Payroll",
                     rows=[{"code": "OTHER", "account": "6520"}],
                     add_accounts=[{"number": "6520", "name": "Payroll Taxes", "parent": "2000"}])
    assert first.status == "committed", first.text
    added = [{"number": "6120", "name": "Payroll Taxes", "parent": "6000"}]
    for said in ("Payroll Taxes", "payroll taxes"):
        with pytest.raises(Refusal) as caught:
            _propose_map(b, [{"code": "ER_TAX", "account": said}], added)
        assert caught.value.code == "account_ambiguous"
        assert "6120, 6520" in caught.value.args[0]
    twins = [{"number": "6120", "name": "Benefits", "parent": "6000"},
             {"number": "2150", "name": "Benefits", "parent": "2000"}]
    with pytest.raises(Refusal) as caught:
        _propose_map(b, [{"code": "ER_TAX", "account": "Benefits"}], twins)
    assert caught.value.code == "account_ambiguous"
    # by number the saved map is the one the card showed
    card = _propose_map(b, [{"code": "ER_TAX", "account": "6120"}], added)
    assert "imports into 6120 Payroll Taxes" in " ".join(t for _label, t in card.card["lines"])
    made = approvals.approve(b.engine, card.approval_id, card.digest)
    assert made.status == "committed", made.text
    assert [r["account"] for r in made.data["rows"]] == ["6120"]


def test_the_saved_map_is_the_one_the_card_showed(engine):
    b = _books(engine)
    _map(b, adds=ADDS)
    # "Federal Withholding" fits one account in the books; the card also adds one it would fit
    card = _propose_map(b, [{"code": "FED_WH", "account": "Federal Withholding"}],
                        [{"number": "2150", "name": "Federal Withholding Extra", "parent": "2000"}])
    assert card.status == "card", card.text
    assert "imports into 2130 " in " ".join(t for _label, t in card.card["lines"])
    made = approvals.approve(b.engine, card.approval_id, card.digest)
    assert made.status == "committed", made.text
    assert [r["account"] for r in made.data["rows"]] == ["2130"]


def test_the_map_card_names_the_system_of_record(engine):
    b = _books(engine)
    rows = [{"code": "GROSS", "account": "6100"}]
    first = _propose_map(b, rows)
    assert "Acme Payroll becomes the payroll system of record" in " ".join(
        t for _label, t in first.card["lines"])
    assert approvals.approve(b.engine, first.approval_id, first.digest).status == "committed"
    other = _propose_map(b, rows, provider="Beta Payroll")
    assert ("Beta Payroll becomes the payroll system of record, in place of Acme Payroll"
            in " ".join(t for _label, t in other.card["lines"]))


@pytest.mark.postgres_only("more than one person in one books file")
def test_reversing_a_run_needs_the_reverse_right(engine):
    b = _books(engine)
    _map(b, adds=ADDS)
    card = _typed(b, engine, TYPED)
    assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"
    with b.engine.begin() as conn:
        token = admin.add_principal(conn, "NoReverse", ["view", "draft", "approve", "post"], [b.company])
        person = principals.authenticate(conn, token)
    reverse = approvals.propose(b.engine, REGISTRY.contracts["reverse_pay_run"],
                                {"run": "PR-2026-00001"}, company_id=b.company)
    with pytest.raises(Refusal) as caught:
        approvals.approve(b.engine, reverse.approval_id, reverse.digest, principal=person)
    assert caught.value.code == "forbidden"
    assert _runs(b)[0]["status"] == "posted"


def test_amounts_have_one_spelling(engine):
    b = _books(engine)
    _map(b, adds=ADDS)
    _file(b, name="zeros.csv", text="Code,Debit,Credit\nGROSS,5000,0.00\nNET,0.00,5000.0\n")
    card = _import(b, engine, file="zeros.csv")
    assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"
    assert _runs(b)[0]["total"] == "5000.00"
    with b.engine.connect() as conn:
        kept = conn.execute(select(pt.pay_run_line.c.debit, pt.pay_run_line.c.credit).where(
            pt.pay_run_line.c.company_id == b.company).order_by(pt.pay_run_line.c.line_no)).all()
    assert [tuple(row) for row in kept] == [("5000.00", "0.00"), ("0.00", "5000.00")]
    # the same amounts written another way are the same run
    with pytest.raises(Refusal) as caught:
        _typed(b, engine, [{"code": "GROSS", "debit": "5000.00"}, {"code": "NET", "credit": "5000"}])
    assert caught.value.code == "pay_run_exists"
    for said in ("1e3", "1_000", "+5", "-5"):
        with pytest.raises(Refusal) as caught_spelling:
            _typed(b, engine, [{"code": "GROSS", "debit": said}], run_id="R-0700")
        assert caught_spelling.value.code == "pay_bad_amount", said


def test_a_run_id_two_providers_use_is_not_guessed(engine):
    b = _books(engine)
    _map(b, adds=ADDS)
    _, beta = b.run("set_payroll_map", provider="Beta Payroll",
                    rows=[{"code": code, "account": account} for code, account in ROWS])
    assert beta.status == "committed", beta.text
    other_total = [{**line, "debit": "5001.00"} if line["code"] == "GROSS" else line for line in TYPED]
    other_total = [{**line, "credit": "3912.37"} if line["code"] == "NET" else line for line in other_total]
    for provider, lines in (("Acme Payroll", TYPED), ("Beta Payroll", other_total)):
        card = _typed(b, engine, lines, provider=provider)
        assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"
    with pytest.raises(Refusal) as caught:
        approvals.propose(b.engine, REGISTRY.contracts["reverse_pay_run"], {"run": "R-0101"},
                          company_id=b.company)
    assert caught.value.code == "pay_run_ambiguous"
    assert "PR-2026-00001 (Acme Payroll), PR-2026-00002 (Beta Payroll)" in caught.value.args[0]


def test_the_list_of_pay_runs_gives_the_number_of_all_that_match(engine):
    """Fifty runs are listed; the number in the data and in the first line counts every run that matches."""
    b = _books(engine)
    _map(b, adds=ADDS)
    card = _typed(b, engine, TYPED)
    assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"
    contract = REGISTRY.contracts["list_pay_runs"]

    def listed(**args):
        with b.engine.connect() as conn:
            return contract.run(b.ctx(conn), contract.input_model(**args))

    one = listed()
    assert one.data.get("matching") == 1 and len(one.data["runs"]) == 1
    assert one.text.splitlines()[0] == "Pay runs shown: 1."
    stored = _runs(b)[0]
    with b.engine.begin() as conn:
        conn.execute(pt.pay_run.insert(), [
            {**stored, "id": new_id(), "run_id": f"R-{n}", "number": f"PR-2026-{n:05d}", "operation_key": new_id()}
            for n in range(2, 52)])
    many = listed()
    assert many.data.get("matching") == 51 and len(many.data["runs"]) == 50
    assert many.text.splitlines()[0] == "Pay runs shown: 50 of 51, the newest."
    none = listed(status="reversed")
    assert none.data.get("matching") == 0 and none.text == ("No pay runs with status reversed. "
                                                         "These books have runs from: Acme Payroll.")
