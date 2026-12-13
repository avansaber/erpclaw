"""The exchange revaluation report: each stored revaluation run and each reversal on its own posting date.

USD books. Stored rates: EUR 1.08 from 1 Oct 2026, 1.09 from 20 Oct and 1.11 from 20 Nov. Rhein Motoren GmbH owes
an invoice of 400.00 EUR of 10 Oct (432.00 in the books); Berlin Parts is owed a bill of 800.00 EUR for
Electricity of 14 Oct (864.00). Two approved runs: as of 31 Oct at 1.09 (Rhein 436.00, gain 4.00; Berlin Parts
872.00, loss 8.00; reversed on 1 Nov) and as of 30 Nov at 1.11 from the reversed books (Rhein 444.00, gain 12.00;
Berlin Parts 888.00, loss 24.00; reversed on 1 Dec). Today is 10 Dec 2026."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import disable_plugin
from erpclaw_currency import tables as t
from erpclaw_reports import GetReport, run_report

from revaluation_books import CUSTOMER, SUPPLIER, approve, close

TODAY = "2026-12-10"
REPORT = "exchange_revaluation"


def _build(monkeypatch, tmp_path, *, runs: bool = True):
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    owner = door.person(eng)
    approve(eng, owner, "set_up_company", {
        "name": "Revaluation Report Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
        "time_zone": "UTC", "books_start": "2025-01-01"})
    approve(eng, owner, "add_customer", {"name": CUSTOMER})
    approve(eng, owner, "add_supplier", {"name": SUPPLIER})
    approve(eng, owner, "add_item", {"name": "Gearbox", "price": "400.00"})
    for rate, day in (("1.08", "2026-10-01"), ("1.09", "2026-10-20"), ("1.11", "2026-11-20")):
        approve(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": rate, "date": day})
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-10")
    _, posted = approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Gearbox", "quantity": "1", "rate": "400.00"}], "currency": "EUR"})
    invoice = posted["data"]["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-20")
    approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "800.00"}],
        "date": "2026-10-14", "currency": "EUR"})
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    numbers = []
    if runs:
        for as_of in ("2026-10-31", "2026-11-30"):
            _, posted = approve(eng, owner, "revalue_open_balances", {"as_of": as_of})
            numbers.append(posted["data"]["number"])
    return eng, owner, invoice, numbers


@pytest.fixture
def books(monkeypatch, tmp_path):
    eng, owner, invoice, numbers = _build(monkeypatch, tmp_path)
    try:
        yield eng, owner, invoice, numbers
    finally:
        close(eng)


@pytest.fixture
def bare_books(monkeypatch, tmp_path):
    eng, owner, invoice, _ = _build(monkeypatch, tmp_path, runs=False)
    try:
        yield eng, owner
    finally:
        close(eng)


def _window(start: str, end: str) -> dict:
    return {"kind": "from_to", "start": start, "end": end}


def _report(eng, owner, start: str, end: str) -> dict:
    out = door.act(eng, "get_report", {"report": REPORT, "period": _window(start, end)}, owner)
    assert out["kind"] == "read", out
    assert out["data"]["report"] == REPORT
    return out


def _row(day, run, kind, account, party, foreign, rate, before, after, gain) -> dict:
    return {"date": day, "run": run, "kind": kind, "account": account, "party": party,
            "transaction_currency": "EUR", "foreign_balance": foreign, "rate": rate,
            "books_before": before, "books_after": after, "gain": gain}


def _first_run(n1: str) -> list[dict]:
    return [_row("2026-10-31", n1, "revaluation", "1200", CUSTOMER, "400.00", "1.09", "432.00", "436.00", "4.00"),
            _row("2026-10-31", n1, "revaluation", "2100", SUPPLIER, "800.00", "1.09", "864.00", "872.00", "-8.00")]


def _first_reversal(n1: str) -> list[dict]:
    return [_row("2026-11-01", n1, "reversal", "1200", CUSTOMER, "400.00", "1.09", "436.00", "432.00", "-4.00"),
            _row("2026-11-01", n1, "reversal", "2100", SUPPLIER, "800.00", "1.09", "872.00", "864.00", "8.00")]


def _second_run(n2: str) -> list[dict]:
    return [_row("2026-11-30", n2, "revaluation", "1200", CUSTOMER, "400.00", "1.11", "432.00", "444.00", "12.00"),
            _row("2026-11-30", n2, "revaluation", "2100", SUPPLIER, "800.00", "1.11", "864.00", "888.00",
                 "-24.00")]


def _second_reversal(n2: str) -> list[dict]:
    return [_row("2026-12-01", n2, "reversal", "1200", CUSTOMER, "400.00", "1.11", "444.00", "432.00", "-12.00"),
            _row("2026-12-01", n2, "reversal", "2100", SUPPLIER, "800.00", "1.11", "888.00", "864.00", "24.00")]


def _pl_line(eng, owner, start: str, end: str, number: str) -> str:
    out = door.act(eng, "get_report", {"report": "profit_and_loss", "period": _window(start, end)}, owner)
    assert out["kind"] == "read", out
    return next(r["amount"] for r in out["data"]["rows"] if r["number"] == number)


def test_a_window_over_two_runs_counts_each_move_once(books):
    eng, owner, _, (n1, n2) = books
    out = _report(eng, owner, "2026-10-01", "2026-11-30")
    data = out["data"]
    assert (data["currency"], data["from"], data["to"]) == ("USD", "2026-10-01", "2026-11-30")
    assert data["rows"] == _first_run(n1) + _first_reversal(n1) + _second_run(n2)
    # the runs alone would give a loss of 16.00: each reversal takes its run back on its own date
    assert data["total"] == "-12.00"
    lines = out["text"].split("\n")
    assert lines[0] == "Exchange revaluation 01 Oct 2026 to 30 Nov 2026: net unrealized loss 12.00."
    assert lines[1] == (f"  31 Oct 2026 {n1} revaluation 1200 Rhein Motoren GmbH 400.00 EUR at 1.09: "
                        "432.00 to 436.00, gain 4.00")
    assert lines[2] == (f"  31 Oct 2026 {n1} revaluation 2100 Berlin Parts 800.00 EUR at 1.09: "
                        "864.00 to 872.00, loss 8.00")
    assert lines[3] == (f"  01 Nov 2026 {n1} reversal 1200 Rhein Motoren GmbH 400.00 EUR at 1.09: "
                        "436.00 to 432.00, loss 4.00")
    assert len(lines) == 7
    assert [(a["what"], a["value"]) for a in out["amounts"]][:4] == [
        ("total", "12.00"), ("row", "432.00"), ("row", "436.00"), ("row", "4.00")]
    assert _pl_line(eng, owner, "2026-10-01", "2026-11-30", "6820") == "12.00"


def test_each_reversal_shows_on_its_own_date(books):
    eng, owner, _, (n1, n2) = books
    november = _report(eng, owner, "2026-11-01", "2026-11-30")["data"]
    assert november["rows"] == _first_reversal(n1) + _second_run(n2)
    assert november["total"] == "-8.00"
    assert _pl_line(eng, owner, "2026-11-01", "2026-11-30", "6820") == "8.00"
    december = _report(eng, owner, "2026-12-01", TODAY)
    assert december["data"]["rows"] == _second_reversal(n2)
    assert december["data"]["total"] == "12.00"
    assert december["text"].split("\n")[0] == (
        "Exchange revaluation 01 Dec 2026 to 10 Dec 2026: net unrealized gain 12.00.")


def test_a_later_rate_never_changes_a_run(books):
    eng, owner, _, (n1, n2) = books
    before = _report(eng, owner, "2026-10-01", "2026-11-30")
    approve(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.20", "date": "2026-10-20"})
    approve(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.25", "date": "2026-12-05"})
    with eng.connect() as conn:
        stored = {r.rate_date.isoformat(): str(r.rate) for r in conn.execute(select(t.currency_rate))}
    assert stored["2026-10-20"] == "1.2"
    after = _report(eng, owner, "2026-10-01", "2026-11-30")
    assert after["data"]["rows"] == _first_run(n1) + _first_reversal(n1) + _second_run(n2)
    assert {r["rate"] for r in after["data"]["rows"]} == {"1.09", "1.11"}
    assert after["data"]["total"] == "-12.00"
    assert after["text"] == before["text"]


def test_a_typed_closing_rate_shows_as_stored(bare_books):
    eng, owner = bare_books
    _, posted = approve(eng, owner, "revalue_open_balances",
                        {"as_of": "2026-10-31", "rates": [{"currency": "EUR", "rate": "1.095"}]})
    number = posted["data"]["number"]
    with eng.connect() as conn:
        assert "1.095" not in {str(r) for r in conn.execute(select(t.currency_rate.c.rate)).scalars()}
    out = _report(eng, owner, "2026-10-01", "2026-10-31")
    assert out["data"]["rows"] == [
        _row("2026-10-31", number, "revaluation", "1200", CUSTOMER, "400.00", "1.095", "432.00", "438.00", "6.00"),
        _row("2026-10-31", number, "revaluation", "2100", SUPPLIER, "800.00", "1.095", "864.00", "876.00",
             "-12.00")]
    assert out["data"]["total"] == "-6.00"
    assert (f"  31 Oct 2026 {number} revaluation 2100 Berlin Parts 800.00 EUR at 1.095: 864.00 to 876.00, "
            "loss 12.00") in out["text"].split("\n")


def test_realized_gains_and_hand_journals_stay_out(books, monkeypatch):
    eng, owner, invoice, (_, n2) = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-05")
    approve(eng, owner, "record_payment", {"invoice": invoice, "amount": "400.00", "rate": "1.11"})
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    approve(eng, owner, "record_journal", {"date": "2026-12-03", "lines": [
        {"account": "6820", "debit": "10.00", "credit": None},
        {"account": "1100", "debit": None, "credit": "10.00"}]})
    out = _report(eng, owner, "2026-12-01", TODAY)
    assert out["data"]["rows"] == _second_reversal(n2)
    assert out["data"]["total"] == "12.00"
    assert _pl_line(eng, owner, "2026-12-01", TODAY, "6810") == "-12.00"
    assert _pl_line(eng, owner, "2026-12-01", TODAY, "6820") == "-2.00"


def test_the_run_net_equals_its_unrealized_lines(books):
    eng, owner, _, numbers = books
    rows = _report(eng, owner, "2026-10-01", TODAY)["data"]["rows"]
    e, a = m.ledger_entry, m.account
    with eng.connect() as conn:
        runs = conn.execute(select(t.currency_revaluation_run).order_by(
            t.currency_revaluation_run.c.as_of)).mappings().all()

        def unrealized(posting_id: str) -> Decimal:
            lines = conn.execute(select(e.c.functional_debit, e.c.functional_credit).join(
                a, a.c.id == e.c.account_id).where(e.c.posting_id == posting_id, a.c.number == "6820")).all()
            return sum((credit - debit for debit, credit in lines), Decimal(0))

        nets = [(r["number"], unrealized(r["posting_id"]), unrealized(r["reversal_posting_id"])) for r in runs]
    assert [n for n, _, _ in nets] == numbers
    assert [(run, back) for _, run, back in nets] == [
        (Decimal("-4.00"), Decimal("4.00")), (Decimal("-12.00"), Decimal("12.00"))]
    for number, run, back in nets:
        for kind, want in (("revaluation", run), ("reversal", back)):
            got = sum((Decimal(r["gain"]) for r in rows if r["run"] == number and r["kind"] == kind), Decimal(0))
            assert got == want, (number, kind)


def test_no_run_in_the_window(books):
    eng, owner, _, _ = books
    out = _report(eng, owner, "2026-09-01", "2026-09-30")
    assert (out["data"]["rows"], out["data"]["total"]) == ([], "0.00")
    assert out["text"] == "No entries in that period."


def test_as_of_is_refused(books):
    eng, owner, _, _ = books
    for day in ("2026-11-30", TODAY):
        out = door.act(eng, "get_report", {"report": REPORT, "as_of": day}, owner)
        assert out["kind"] == "refusal", out
        assert (out["code"], out["field"], out["text"]) == (
            "report_date_unsupported", "as_of", "This report covers a period: send a period, not as_of.")


def test_the_report_is_refused_while_currency_is_off(books):
    eng, owner, _, _ = books
    with eng.begin() as conn:
        disable_plugin(conn, "currency")
    out = door.act(eng, "get_report", {"report": REPORT}, owner)
    assert out["kind"] == "switch_on", out
    assert out["next_action"] == "switch_on_plugin"
    with eng.connect() as conn:
        with pytest.raises(Refusal) as caught:
            run_report(company_ctx(conn), GetReport(report=REPORT))
    assert caught.value.code == "plugin_not_enabled"
    assert caught.value.data == {"plugin": "currency"}
