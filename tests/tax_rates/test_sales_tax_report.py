"""The sales tax report: per tax for a period, with owed before and at the end.

The figures are the same shared math as the tax owed figure and the tax
payment cards, shown in full: sales base, tax collected, tax on bills, paid
to the office and owed. Fresh made-up books, through the door.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import text

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, migrate, setup
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, disable_plugin, load_plugins
from erpclaw_reports import GetReport, run_report
from erpclaw_tax import compute as tax_compute

TODAY = "2026-11-15"
OCTOBER = {"kind": "from_to", "start": "2026-10-01", "end": "2026-10-31"}
NOVEMBER = {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-30"}
SUPPLIER = "City Power"


def _play(eng, owner, action, fields, monkeypatch, day=TODAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


@pytest.fixture
def books(monkeypatch, tmp_path):
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Tax Figures Co", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        for action, fields in (("add_customer", {"name": "Bright Dental"}),
                               ("add_supplier", {"name": SUPPLIER}),
                               ("add_item", {"name": "Cleaning", "price": "100.00", "kind": "service"}),
                               ("add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"}),
                               ("add_tax_rate", {"name": "VAT21", "kind": "sale", "rate": "21"}),
                               ("add_tax_rate", {"name": "EXEMPT0", "kind": "sale", "rate": "0"}),
                               ("add_tax_rate", {"name": "INPUT6", "kind": "purchase", "rate": "6"}),
                               ("add_tax_rate", {"name": "INPUT0", "kind": "purchase", "rate": "0"})):
            _play(eng, owner, action, fields, monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _common(eng, owner, monkeypatch):
    """20 Oct: an invoice of 5 Cleaning with VAT, a bill of 250.00 on
    Electricity with INPUT6, and a tax payment of 60.00 for VAT on 25 Oct;
    5 Nov: an invoice of 2 Cleaning with VAT."""
    _, posted = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental",
        "items": [{"item": "Cleaning", "quantity": "5", "taxes": ["VAT"]}]},
        monkeypatch, "2026-10-20")
    october_invoice = posted["data"]["number"]
    _play(eng, owner, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "250.00", "taxes": ["INPUT6"]}],
        "date": "2026-10-20", "due_date": "2026-11-20"}, monkeypatch)
    _play(eng, owner, "record_tax_payment",
          {"tax": "VAT", "amount": "60.00", "date": "2026-10-25"}, monkeypatch)
    _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental",
        "items": [{"item": "Cleaning", "quantity": "2", "taxes": ["VAT"]}]},
        monkeypatch, "2026-11-05")
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    return october_invoice


def _report(eng, owner, period=None, **fields):
    sent = {"report": "sales_tax", **fields}
    if period is not None:
        sent["period"] = dict(period)
    out = door.act(eng, "get_report", sent, owner)
    assert out["kind"] == "read", out
    return out


def _metric(eng, owner, period=None):
    sent = {"metric": "tax_owed"}
    if period is not None:
        sent["period"] = dict(period)
    out = door.act(eng, "get_metric", sent, owner)
    assert out["kind"] == "read", out
    return out


def _row(out, name):
    return next(r for r in out["data"]["rows"] if r["tax"] == name)


def _zero_row(name):
    return {"tax": name, "base": "0.00", "collected": "0.00", "on_bills": "0.00",
            "paid": "0.00", "other": "0.00", "owed": "0.00", "owed_before": "0.00",
            "before_move": "0.00", "owed_at_end": "0.00", "checks": []}


def test_each_tax_for_a_period(books, monkeypatch):
    eng, owner = books
    _common(eng, owner, monkeypatch)
    out = _report(eng, owner, OCTOBER)
    data = out["data"]
    assert (data["report"], data["from"], data["to"], data["basis"], data["currency"]) == (
        "sales_tax", "2026-10-01", "2026-10-31", "accrual", "USD")
    assert [r["tax"] for r in data["rows"]] == ["EXEMPT0", "INPUT0", "INPUT6", "VAT", "VAT21"]
    assert _row(out, "VAT") == {
        "tax": "VAT", "base": "500.00", "collected": "100.00", "on_bills": "0.00",
        "paid": "60.00", "other": "0.00", "owed": "40.00", "owed_before": "0.00",
        "before_move": "0.00", "owed_at_end": "40.00", "checks": []}
    assert _row(out, "INPUT6") == {
        "tax": "INPUT6", "base": "0.00", "collected": "0.00", "on_bills": "15.00",
        "paid": "0.00", "other": "0.00", "owed": "-15.00", "owed_before": "0.00",
        "before_move": "0.00", "owed_at_end": "-15.00", "checks": []}
    for name in ("EXEMPT0", "INPUT0", "VAT21"):
        assert _row(out, name) == _zero_row(name), name
    assert (data["total"], data["total_at_end"]) == ("25.00", "25.00")
    assert "accrual: 25.00 owed at 31 Oct 2026, 25.00 more than at the start of the period." in out["text"]
    assert ("  VAT: sales 500.00, tax collected 100.00, on bills 0.00, "
            "paid to the office 60.00, owed 40.00; owed before 0.00, "
            "owed at the end 40.00.") in out["text"], out["text"]
    assert out["amounts"][:2] == [
        {"what": "total", "of": "owed at the end", "value": "25.00", "currency": "USD"},
        {"what": "total", "of": "owed for the period", "value": "25.00", "currency": "USD"}]
    assert all(a["what"] == "row" for a in out["amounts"][2:])
    assert {"what": "row", "of": "VAT owed", "value": "40.00", "currency": "USD"} in out["amounts"]


def test_the_head_gives_what_is_owed_at_the_end_and_how_far_it_moved(books, monkeypatch):
    """A month that starts with tax owed: the end balance first, then the move since the start, as the text reads."""
    eng, owner = books
    _common(eng, owner, monkeypatch)
    out = _report(eng, owner, NOVEMBER)
    assert "accrual: 65.00 owed at 30 Nov 2026, 40.00 more than at the start of the period." in out["text"]
    assert out["amounts"][:2] == [
        {"what": "total", "of": "owed at the end", "value": "65.00", "currency": "USD"},
        {"what": "total", "of": "owed for the period", "value": "40.00", "currency": "USD"}]



def test_the_head_says_zero_more_when_the_month_had_no_moves(books, monkeypatch):
    """One invoice in October, nothing in November: the tax owed carries over and the head says 0.00 more."""
    eng, owner = books
    _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental",
        "items": [{"item": "Cleaning", "quantity": "1", "taxes": ["VAT"]}]},
        monkeypatch, "2026-10-20")
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    out = _report(eng, owner, NOVEMBER)
    assert "accrual: 20.00 owed at 30 Nov 2026, 0.00 more than at the start of the period." in out["text"]
    assert out["amounts"][:2] == [
        {"what": "total", "of": "owed at the end", "value": "20.00", "currency": "USD"},
        {"what": "total", "of": "owed for the period", "value": "0.00", "currency": "USD"}]
    assert (out["data"]["total"], out["data"]["total_at_end"]) == ("0.00", "20.00")


def test_the_head_says_less_when_the_tax_owed_went_down(books, monkeypatch):
    """A month with a payment and no sales: the move is a fall, the text gives it without a sign, and so does the list."""
    eng, owner = books
    _common(eng, owner, monkeypatch)
    _play(eng, owner, "record_tax_payment",
          {"tax": "VAT", "amount": "50.00", "date": "2026-12-02"}, monkeypatch, "2026-12-02")
    out = _report(eng, owner, {"kind": "from_to", "start": "2026-12-01", "end": "2026-12-31"})
    assert "accrual: 15.00 owed at 31 Dec 2026, 50.00 less than at the start of the period." in out["text"]
    assert out["amounts"][:2] == [
        {"what": "total", "of": "owed at the end", "value": "15.00", "currency": "USD"},
        {"what": "total", "of": "less than at the start of the period", "value": "50.00", "currency": "USD"}]
    assert out["data"]["total"] == "-50.00"


def test_the_report_equals_the_tax_owed_figure(books, monkeypatch):
    eng, owner = books
    _common(eng, owner, monkeypatch)
    for period in (OCTOBER, NOVEMBER, None):
        report = _report(eng, owner, period)
        metric = _metric(eng, owner, period)
        by_name = {r["name"]: r["value"] for r in metric["data"]["rows"]}
        for row in report["data"]["rows"]:
            assert Decimal(row["owed_at_end"]) == Decimal(by_name[row["tax"]]), (period, row)
        assert Decimal(report["data"]["total_at_end"]) == Decimal(metric["data"]["value"]), period
        assert (report["data"]["from"], report["data"]["to"]) == (
            metric["data"]["from"], metric["data"]["to"]), period
    november = _report(eng, owner, NOVEMBER)
    vat = _row(november, "VAT")
    assert (vat["owed"], vat["owed_before"], vat["owed_at_end"]) == ("40.00", "40.00", "80.00")
    inp = _row(november, "INPUT6")
    assert (inp["owed"], inp["owed_before"], inp["owed_at_end"]) == ("0.00", "-15.00", "-15.00")
    assert (november["data"]["total"], november["data"]["total_at_end"]) == ("40.00", "65.00")
    this_year = _report(eng, owner)
    assert (this_year["data"]["from"], this_year["data"]["to"]) == ("2026-01-01", "2026-11-15")
    assert "this year" in this_year["text"], this_year["text"]


def test_owed_at_the_end_is_owed_before_plus_the_period_and_the_card(books, monkeypatch):
    eng, owner = books
    _common(eng, owner, monkeypatch)
    for period in (OCTOBER, NOVEMBER):
        out = _report(eng, owner, period)
        for row in out["data"]["rows"]:
            assert Decimal(row["owed_before"]) + Decimal(row["owed"]) == Decimal(
                row["owed_at_end"]), (period, row)
    to_today = _report(eng, owner, {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-15"})
    assert _row(to_today, "VAT")["owed_at_end"] == "80.00"
    card = door.act(eng, "record_tax_payment",
                    {"tax": "VAT", "amount": "1.00", "date": "2026-11-15"}, owner)
    assert card["kind"] == "card", card
    owed_before = next(r for r in card["rows"] if r["label"] == "Owed before")
    assert Decimal(owed_before["value"].split()[0]) == Decimal("80.00"), card["rows"]


def test_a_cancel_counts_on_its_own_date(books, monkeypatch):
    eng, owner = books
    october_invoice = _common(eng, owner, monkeypatch)
    _play(eng, owner, "cancel_invoice", {"invoice": october_invoice}, monkeypatch)
    october = _report(eng, owner, OCTOBER)
    assert (_row(october, "VAT")["base"], _row(october, "VAT")["collected"]) == ("500.00", "100.00")
    november = _report(eng, owner, NOVEMBER)
    assert (_row(november, "VAT")["base"], _row(november, "VAT")["collected"]) == ("-300.00", "-60.00")


def test_fields_the_report_does_not_take_are_refused(books):
    eng, owner = books
    for fields in ({"as_of": "2026-10-31"}, {"as_of": TODAY}):
        out = door.act(eng, "get_report", {"report": "sales_tax", **fields}, owner)
        assert out["kind"] == "refusal", out
        assert (out["code"], out["field"], out["text"]) == (
            "report_date_unsupported", "as_of",
            "The sales tax report covers a period: send a period, not a date."), out
    out = door.act(eng, "get_report", {"report": "sales_tax", "customer": "Bright Dental"}, owner)
    assert out["kind"] == "refusal", out
    assert (out["code"], out["field"], out["text"]) == (
        "report_filter_unsupported", "customer",
        "The sales tax report covers the whole books: it takes no customer."), out
    both = door.act(eng, "get_report",
                    {"report": "sales_tax", "supplier": SUPPLIER, "customer": "Bright Dental"}, owner)
    assert (both["code"], both["field"]) == ("report_filter_unsupported", "customer"), both


@pytest.fixture
def plain_books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company", {
            "name": "As Of Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, monkeypatch, "2025-01-01")
        _play(eng, owner, "add_customer", {"name": "Acme Corporation"}, monkeypatch, "2025-01-01")
        _play(eng, owner, "add_supplier", {"name": SUPPLIER}, monkeypatch, "2025-01-01")
        _play(eng, owner, "add_item", {"name": "Service", "price": "100.00"}, monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def test_no_tax_set_up(plain_books):
    eng, owner = plain_books
    out = _report(eng, owner)
    assert out["text"] == "No sales tax is set up in these books.", out["text"]
    assert out["data"]["rows"] == []
    assert out["data"]["total"] is None and out["data"]["total_at_end"] is None
    assert out["data"]["basis"] == "accrual"
    assert out["amounts"] == []


def test_tax_off_is_refused_through_the_register(books):
    eng, owner = books
    with eng.begin() as conn:
        disable_plugin(conn, "tax")
    out = door.act(eng, "get_report", {"report": "sales_tax"}, owner)
    assert out["kind"] == "switch_on", out
    assert out["next_action"] == "switch_on_plugin", out
    with eng.connect() as conn:
        with pytest.raises(Refusal) as caught:
            run_report(company_ctx(conn), GetReport(report="sales_tax"))
    assert caught.value.code == "plugin_not_enabled"
    assert caught.value.data == {"plugin": "tax"}
    assert "tax" in caught.value.message


@pytest.fixture
def foreign_books(monkeypatch, tmp_path):
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company", {
            "name": "KWD Books Co", "currency": "KWD", "fiscal_year_start_month": 1,
            "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
            monkeypatch, "2025-01-01")
        for action, fields in (("add_supplier", {"name": SUPPLIER}),
                               ("add_customer", {"name": "Osaka Dental"}),
                               ("add_item", {"name": "Checkup", "price": "50", "kind": "service"}),
                               ("add_tax_rate", {"name": "INPUT10", "kind": "purchase", "rate": "10"}),
                               ("add_tax_rate", {"name": "INPUT65", "kind": "purchase", "rate": "6.5"}),
                               ("add_tax_rate", {"name": "VAT65", "kind": "sale", "rate": "6.5"})):
            _play(eng, owner, action, fields, monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _upgrade_tax_rows(eng):
    with eng.begin() as conn:
        conn.execute(text("DROP TABLE tax_item"))  # books of that age have no table of items' taxes: tax_0007 makes it
        assert conn.execute(text("UPDATE alembic_version SET version_num = 'tax_0003' "
                                 "WHERE version_num LIKE 'tax\\_%'")).rowcount == 1
        migrate.upgrade_plugin(conn, "tax")


@pytest.mark.postgres_only(reason="migration history")
def test_the_check_lines_show(foreign_books, monkeypatch):
    eng, owner = foreign_books
    old = pytest.MonkeyPatch()
    old.setattr(tax_compute, "_document_currency", lambda ctx, said: ctx.currency)
    bill = _play(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "date": "2026-11-10", "due_date": "2026-12-10",
        "currency": "USD", "rate": "0.307",
        "lines": [{"account": "Electricity", "amount": "10.07", "taxes": ["INPUT65"]},
                  {"account": "Electricity", "amount": "100.00", "taxes": ["INPUT10"]}]},
        monkeypatch)[1]["data"]["number"]
    invoice = _play(eng, owner, "create_invoice", {
        "customer": "Osaka Dental", "currency": "USD", "rate": "0.307", "discount_amount": "10.00",
        "items": [{"item": "Checkup", "quantity": "1", "rate": "20.07", "taxes": ["VAT65"]}]},
        monkeypatch)[1]["data"]["number"]
    old.undo()
    _upgrade_tax_rows(eng)
    out = _report(eng, owner, NOVEMBER)
    assert f"check {bill}: its tax rows give 0.200, its posting holds 0.203" in out["text"], out["text"]
    assert f"check {invoice}: its tax rows give 0.200, its posting holds 0.203" in out["text"], out["text"]
    assert _row(out, "INPUT65")["checks"] == [
        {"number": bill, "rows": "0.200", "ledger": "0.203"}]
    assert _row(out, "VAT65")["checks"] == [
        {"number": invoice, "rows": "0.200", "ledger": "0.203"}]
    assert _row(out, "INPUT10")["checks"] == []


def test_tax_declares_one_report(books):
    load_plugins()
    assert [r.name for r in REGISTRY.plugins["tax"].reports] == ["sales_tax"]
    assert REGISTRY.plugins["tax"].manifest.reports == ["sales_tax"]
    enum = REGISTRY.contracts["get_report"].tool_schema()["function"]["parameters"]["properties"][
        "report"]["enum"]
    assert enum.count("sales_tax") == 1
    assert REGISTRY.report_plugin["sales_tax"] == "tax"
    assert len(REGISTRY.plugins["reports"].reports) == 11
    without_tax = sum(len(getattr(p, "reports", []) or [])
                      for name, p in REGISTRY.plugins.items() if name != "tax")
    assert [r.name for r in REGISTRY.plugins["maintenance"].reports] == ["maintenance_open_work"]
    assert [r.name for r in REGISTRY.plugins["quality"].reports] == ["quality_open_inspections",
                                                                    "quality_open_non_conformances"]
    assert [r.name for r in REGISTRY.plugins["pos"].reports] == ["pos_session_report"]
    assert [r.name for r in REGISTRY.plugins["budgets"].reports] == ["budget_against_actual"]
    # Reports 11, Purchases 4, Assets 2, Quality 2, Budgets 1, Currency 1, Manufacturing 1, Projects 1, Maintenance 1,
    # Point of sale 1
    assert without_tax == 25
