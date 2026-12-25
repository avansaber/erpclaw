"""A bill another plugin makes through the purchases services, inside its own approved card: a normal bill, an
opening bill on the books' start, each refusal, the preview that writes nothing, what the payables reads and reports
count, the bill's state, and the maker's say before a cancel."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

import planted_bill_maker as maker
import service_plugins as sp  # tests/ is on the path (pytest rootdir)
from erpclaw_core import approvals, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_purchases import tables as t
from tests.support.books import changed, picture

INITECH, PIED = "Initech Supply", "Pied Piper Parts"
START = date(2025, 1, 1)  # the base books' start: the first day of their first financial year
B771 = {"original_date": "2025-12-15", "old_number": "B-771"}
B772 = {"original_date": "2025-12-22", "old_number": "B-772"}


def _run(engine, name: str, args: dict):
    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    return approvals.approve(engine, card.approval_id, card.digest)


def _ok(engine, name: str, args: dict):
    out = _run(engine, name, args)
    assert out.status == "committed", (name, out.status, out.text)
    return out


@pytest.fixture
def books(base_books, monkeypatch):
    maker.ANSWER.update(allow=True, text="")
    maker.ASKED.clear()
    sp.install(monkeypatch, base_books, maker.plugin())
    for name in (INITECH, PIED):
        _ok(base_books, "add_supplier", {"name": name})
    return base_books


def _ids(engine) -> dict:
    with engine.connect() as conn:
        parties = {r.name: r.id for r in conn.execute(select(m.party.c.name, m.party.c.id))}
        accounts = {r.number: r.id for r in conn.execute(select(m.account.c.number, m.account.c.id))}
    return {**parties, **accounts}


def _opening(engine, supplier: str, amount: str, opening: dict, due: str | None = None) -> dict:
    out = {"supplier_id": _ids(engine)[supplier], "lines": [{"amount": amount}], "opening": opening}
    if due is not None:
        out["due_date"] = due
    return out


def _preview(engine, bill: dict) -> dict:
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            return call_service(company_ctx(conn), maker.NAME, "purchases.preview_make_bill", bill)
        finally:
            tx.rollback()


def _refused(engine, bill: dict) -> Refusal:
    with pytest.raises(Refusal) as e:
        _preview(engine, bill)
    return e.value


def _make(engine, *bills: dict) -> list[dict]:
    return _ok(engine, "maker_make_bills", {"bills": list(bills)}).data["bills"]


def _bill(engine, number: str) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(t.purchase_bill).where(t.purchase_bill.c.number == number)).mappings().one())


def _item(engine, bill_id: str) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(supplier_payable).where(
            supplier_payable.c.source_id == bill_id)).mappings().one())


def _posted(engine, voucher_type: str, voucher_id: str) -> list[tuple]:
    """The posting's lines: account number, debit, credit, party name."""
    with engine.connect() as conn:
        posting = conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == voucher_type, m.posting.c.voucher_id == voucher_id)).scalar_one()
        rows = conn.execute(select(m.account.c.number, m.ledger_entry.c.debit, m.ledger_entry.c.credit,
                                   m.party.c.name)
                            .join(m.account, m.account.c.id == m.ledger_entry.c.account_id)
                            .outerjoin(m.party, m.party.c.id == m.ledger_entry.c.party_id)
                            .where(m.ledger_entry.c.posting_id == posting)
                            .order_by(m.ledger_entry.c.line_no)).all()
    return [(r.number, Decimal(r.debit), Decimal(r.credit), r.name) for r in rows]


def _read(engine, action: str, fields: dict) -> dict:
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            ctx = company_ctx(conn)
            contract = REGISTRY.contracts[action]
            return contract.run(ctx, contract.input_model.model_validate(fields))
        finally:
            tx.rollback()


# --- the two modes ---------------------------------------------------------------------------------------------------

def test_a_normal_bill_is_recorded_as_record_bill_records_it_and_names_its_maker(books):
    ids = _ids(books)
    out, = _make(books, {"supplier_id": ids[INITECH], "bill_date": "2026-10-16",
                         "lines": [{"account_id": ids["6200"], "amount": "250.00", "note": "Power"}]})
    bill = _bill(books, out["number"])
    assert (bill["status"], bill["opening"], bill["made_by"], bill["operation_key"], bill["original_date"],
            bill["old_number"]) == ("submitted", False, maker.NAME, None, None, None)
    assert (out["total"], out["bill_date"], out["due_date"]) == ("250.00", "2026-10-16", "2026-11-15")
    assert out["bill_id"] == bill["id"]
    posted = _posted(books, "supplier_bill", bill["id"])
    assert posted[-1] == ("2100", Decimal(0), Decimal("250.00"), INITECH)
    assert [(ln["debit"], ln["credit"], ln["party"]) for ln in out["lines"]] == [
        ("250.00", "0.00", ""), ("0.00", "250.00", INITECH)]
    with books.connect() as conn:
        audit = conn.execute(select(m.audit_log.c.action, m.audit_log.c.detail).where(
            m.audit_log.c.document_id == bill["id"])).all()
    assert [a.action for a in audit] == ["make_bill"] and '"maker": "bill_maker"' in audit[0].detail


def test_an_opening_bill_posts_on_the_books_start_against_the_temporary_opening_account(books):
    out, = _make(books, _opening(books, INITECH, "860.00", B771, due="2026-01-14"))
    bill = _bill(books, out["number"])
    assert (bill["bill_date"], bill["due_date"], bill["original_date"], bill["old_number"], bill["reference"],
            bill["opening"], bill["made_by"]) == (START, date(2026, 1, 14), date(2025, 12, 15), "B-771", "B-771",
                                                  True, maker.NAME)
    assert _posted(books, "supplier_bill", bill["id"]) == [
        ("1910", Decimal("860.00"), Decimal(0), None), ("2100", Decimal(0), Decimal("860.00"), INITECH)]
    item = _item(books, bill["id"])
    assert (item["source_type"], item["due_date"], item["old_reference"], item["posting_date"], item["status"]) == (
        "supplier_bill", date(2026, 1, 14), "B-771", START, "open")


def test_the_two_opening_bills_of_one_file_are_made_under_one_card(books):
    first, second = _make(books, _opening(books, INITECH, "860.00", B771, due="2026-01-14"),
                          _opening(books, PIED, "220.75", B772, due="2026-01-21"))
    assert (first["total"], second["total"]) == ("860.00", "220.75")
    assert _posted(books, "supplier_bill", second["bill_id"]) == [
        ("1910", Decimal("220.75"), Decimal(0), None), ("2100", Decimal(0), Decimal("220.75"), PIED)]
    assert first["number"] != second["number"]


def test_an_opening_bill_with_no_due_date_is_due_by_the_original_date_and_the_supplier_terms(books):
    _ok(books, "change_supplier", {"supplier": PIED, "payment_days": 45})
    assert _preview(books, _opening(books, INITECH, "10.00", B771))["due_date"] == "2026-01-14"
    assert _preview(books, _opening(books, PIED, "10.00", B772))["due_date"] == "2026-02-05"


def test_the_preview_shows_the_books_rows_and_binds_what_it_read(books):
    out = _preview(books, _opening(books, INITECH, "860.00", B771, due="2026-01-14"))
    assert (out["bill_id"], out["number"], out["total"], out["bill_date"], out["due_date"]) == (
        None, None, "860.00", "2025-01-01", "2026-01-14")
    assert out["lines"] == [
        {"account_number": "1910", "account_name": "Temporary Opening", "debit": "860.00", "credit": "0.00",
         "party": ""},
        {"account_number": "2100", "account_name": "Accounts Payable", "debit": "0.00", "credit": "860.00",
         "party": INITECH}]
    assert ["party", _ids(books)[INITECH]] in out["read_set"]
    assert {"label": "Old number", "value": "B-771"} in out["card_rows"]


def test_the_preview_writes_nothing(books):
    before = picture(books)
    _preview(books, _opening(books, INITECH, "860.00", B771, due="2026-01-14"))
    _preview(books, {"supplier_id": _ids(books)[INITECH], "lines": [{"account_id": _ids(books)["6100"],
                                                                       "amount": "5.00"}]})
    assert changed(before, picture(books)) == {}


# --- the refusals ----------------------------------------------------------------------------------------------------

def test_an_opening_bill_names_no_account_and_no_date(books):
    ids = _ids(books)
    with_account = _opening(books, INITECH, "10.00", B771)
    with_account["lines"][0]["account_id"] = ids["6100"]
    with_date = {**_opening(books, INITECH, "10.00", B771), "bill_date": "2025-12-15"}
    for bill in (with_account, with_date):
        r = _refused(books, bill)
        assert r.code == "opening_fields" and "temporary opening account" in r.message


def test_an_old_number_is_unique_among_the_supplier_opening_bills(books):
    out, = _make(books, _opening(books, INITECH, "860.00", B771))
    r = _refused(books, _opening(books, INITECH, "1.00", B771))
    assert (r.code, r.message) == ("opening_number_taken",
                                   f"B-771 is already an opening bill of {INITECH} ({out['number']}).")
    assert _preview(books, _opening(books, PIED, "1.00", B771))["total"] == "1.00"  # another supplier's


@pytest.mark.parametrize("case,code", [
    ("future_original", "future_date"), ("future_bill", "future_date"), ("due_before_bill", "due_before_bill"),
    ("not_expense", "account_not_expense"), ("no_account", "account_missing"), ("zero", "bad_amount"),
    ("not_a_number", "service_input"), ("customer", "bad_party"), ("no_old_number", "service_input"),
    ("tagged", "bill_tags_unavailable")])
def test_each_refusal_reaches_the_caller_unchanged(books, case, code):
    ids = _ids(books)
    normal = {"supplier_id": ids[INITECH], "lines": [{"account_id": ids["6100"], "amount": "5.00"}]}
    bill = {"future_original": _opening(books, INITECH, "1.00", {**B771, "original_date": "2026-10-27"}),
            "future_bill": {**normal, "bill_date": "2026-10-27"},
            "due_before_bill": {**normal, "bill_date": "2026-10-16", "due_date": "2026-10-15"},
            "not_expense": {**normal, "lines": [{"account_id": ids["1910"], "amount": "5.00"}]},
            "no_account": {**normal, "lines": [{"amount": "5.00"}]},
            "zero": {**normal, "lines": [{"account_id": ids["6100"], "amount": "0"}]},
            "not_a_number": {**normal, "lines": [{"account_id": ids["6100"], "amount": "five"}]},
            "customer": {**normal, "supplier_id": ids["Acme Corporation"]},
            "no_old_number": _opening(books, INITECH, "1.00", {**B771, "old_number": "  "}),
            "tagged": {**normal, "lines": [{"account_id": ids["6100"], "amount": "5.00",
                                            "dimensions": {"Department": "North"}}]}}[case]
    assert _refused(books, bill).code == code


def test_an_opening_bill_may_be_due_before_its_bill_date(books):
    out = _preview(books, _opening(books, INITECH, "5.00", {"original_date": "2024-11-15", "old_number": "B-1"},
                                   due="2024-12-15"))
    assert (out["bill_date"], out["due_date"]) == ("2025-01-01", "2024-12-15")


def test_a_supplier_on_hold_refuses_a_normal_bill_but_not_an_opening_bill(books):
    _ok(books, "change_supplier", {"supplier": INITECH, "on_hold": True})
    ids = _ids(books)
    r = _refused(books, {"supplier_id": ids[INITECH], "lines": [{"account_id": ids["6100"], "amount": "5.00"}]})
    assert r.code == "supplier_blocked"
    assert _preview(books, _opening(books, INITECH, "5.00", B771))["total"] == "5.00"


def test_no_temporary_opening_account_refuses(books, monkeypatch):
    real = ledger.account_by_type

    def without(ctx, role):
        if role == "opening_clearing":
            raise Refusal(f"{ctx.company_name} has no opening_clearing account.", "no_opening_clearing_account")
        return real(ctx, role)
    monkeypatch.setattr(ledger, "account_by_type", without)
    assert _refused(books, _opening(books, INITECH, "5.00", B771)).code == "no_opening_clearing_account"


def test_a_locked_start_refuses_the_opening_bill(books):
    _ok(books, "lock_periods", {"through": "2025-01-31"})
    assert _refused(books, _opening(books, INITECH, "860.00", B771)).code == "period_closed"
    card = None
    with pytest.raises(Refusal) as e:
        card = approvals.propose(books, REGISTRY.contracts["maker_make_bills"],
                                 {"bills": [_opening(books, INITECH, "860.00", B771)]})
    assert card is None and e.value.code == "period_closed"


def test_a_plugin_that_opens_a_supplier_item_itself_is_refused(books):
    out = _run(books, "maker_open_item", {"supplier_id": _ids(books)[INITECH]})
    assert (out.status, out.data.get("code")) == ("refused", "not_approved")


# --- what counts it --------------------------------------------------------------------------------------------------

def test_opening_bills_count_in_what_is_owed_and_stay_out_of_purchases_by_vendor(books):
    ids = _ids(books)
    old, = _make(books, _opening(books, INITECH, "860.00", B771, due="2026-01-14"))
    early, = _make(books, _opening(books, PIED, "220.75", {"original_date": "2024-11-15", "old_number": "B-772"},
                                   due="2024-12-15"))
    new, = _make(books, {"supplier_id": ids[INITECH], "bill_date": "2026-10-16",
                         "lines": [{"account_id": ids["6100"], "amount": "100.00"}]})
    payables = _read(books, "get_metric", {"metric": "payables"})
    assert payables.data["value"] == "1180.75"
    unpaid = _read(books, "get_metric", {"metric": "unpaid_bill_count"})
    assert unpaid.data["value"] == "3"
    aged = _read(books, "get_report", {"report": "aged_payables", "as_of": "2026-10-26"})
    rows = {r["bill"]: r for r in aged.data["rows"]}
    assert rows[old["number"]]["old_number"] == "B-771" and rows[early["number"]]["old_number"] == "B-772"
    assert "old_number" not in rows[new["number"]]
    assert rows[early["number"]]["due_date"] == "2024-12-15"
    assert rows[early["number"]]["age_days"] == (date(2026, 10, 26) - date(2024, 12, 15)).days
    assert f"{old['number']} (old B-771) {INITECH}" in aged.text
    vendors = _read(books, "get_report", {"report": "purchases_by_vendor",
                                          "period": {"kind": "from_to", "start": "2024-01-01",
                                                     "end": "2026-10-26"}})
    assert vendors.data["rows"] == [{"supplier": INITECH, "billed": "100.00"}]


def test_pay_supplier_pays_an_opening_bill_and_bill_state_follows(books):
    out, = _make(books, _opening(books, INITECH, "860.00", B771, due="2026-01-14"))

    def state() -> dict:
        with books.connect() as conn:
            tx = conn.begin()
            try:
                return call_service(company_ctx(conn), maker.NAME, "purchases.bill_state",
                                    {"bill_id": out["bill_id"]})
            finally:
                tx.rollback()
    assert state() == {"number": out["number"], "status": "submitted", "total": "860.00",
                       "outstanding": "860.00", "opening": True, "made_by": maker.NAME}
    _ok(books, "pay_supplier", {"supplier": INITECH, "amount": "860.00"})
    assert state()["outstanding"] == "0.00"
    assert _item(books, out["bill_id"])["status"] == "paid"


def test_bill_state_refuses_a_bill_these_books_do_not_have(books):
    with books.connect() as conn:
        tx = conn.begin()
        try:
            with pytest.raises(Refusal) as e:
                call_service(company_ctx(conn), maker.NAME, "purchases.bill_state", {"bill_id": "nope"})
        finally:
            tx.rollback()
    assert e.value.code == "bill_unknown"


# --- the maker's say before a cancel ---------------------------------------------------------------------------------

def _cancel_card(engine, number: str):
    return approvals.propose(engine, REGISTRY.contracts["cancel_bill"], {"bill": number})


def test_the_cancel_card_of_a_made_bill_names_its_maker_and_asks_it(books):
    out, = _make(books, _opening(books, INITECH, "860.00", B771, due="2026-01-14"))
    maker.ANSWER.update(allow=True, text="The move-in batch still lists this bill.")
    card = _cancel_card(books, out["number"])
    assert card.status == "card"
    warnings = card.card["warnings"]
    assert f"{out['number']} was made by {maker.TITLE}." in warnings
    assert "The move-in batch still lists this bill." in warnings
    assert maker.ASKED[-1] == {"kind": "supplier_bill", "document_id": out["bill_id"], "number": out["number"]}
    done = approvals.approve(books, card.approval_id, card.digest)
    assert done.status == "committed", done.text
    with books.connect() as conn:
        reversal = conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == "supplier_bill:reversal",
            m.posting.c.voucher_id == out["bill_id"])).scalar_one()
    assert _posted(books, "supplier_bill:reversal", out["bill_id"]) == [
        ("1910", Decimal(0), Decimal("860.00"), None), ("2100", Decimal("860.00"), Decimal(0), INITECH)]
    assert reversal and _bill(books, out["number"])["status"] == "cancelled"


def test_an_old_number_of_a_cancelled_opening_bill_is_free_again(books):
    out, = _make(books, _opening(books, INITECH, "860.00", B771))
    card = _cancel_card(books, out["number"])
    assert approvals.approve(books, card.approval_id, card.digest).status == "committed"
    again, = _make(books, _opening(books, INITECH, "680.00", B771))
    assert again["number"] != out["number"]
    assert (_bill(books, out["number"])["status"], _bill(books, again["number"])["old_number"]) == (
        "cancelled", "B-771")


def test_a_maker_that_says_no_refuses_the_cancel(books):
    out, = _make(books, _opening(books, INITECH, "860.00", B771))
    maker.ANSWER.update(allow=False, text="Undo the move-in batch first.")
    with pytest.raises(Refusal) as e:
        _cancel_card(books, out["number"])
    assert (e.value.code, e.value.message) == ("maker_refused", "Undo the move-in batch first.")
    maker.ANSWER.update(allow=True, text="")
    card = _cancel_card(books, out["number"])
    maker.ANSWER.update(allow=False, text="Undo the move-in batch first.")
    done = approvals.approve(books, card.approval_id, card.digest)
    assert done.status == "superseded" and "Undo the move-in batch first." in done.text
    assert _bill(books, out["number"])["status"] == "submitted"


def test_a_recorded_bill_is_unchanged_and_its_cancel_card_names_no_maker(books):
    out = _ok(books, "record_bill", {"supplier": INITECH, "date": "2026-10-16",
                                      "lines": [{"account": "6100", "amount": "250.00"}]})
    bill = _bill(books, out.data["number"])
    assert (bill["made_by"], bill["opening"], bill["original_date"], bill["old_number"]) == (None, False, None, None)
    assert bill["operation_key"] is not None
    item = _item(books, bill["id"])
    assert item["old_reference"] is None
    card = _cancel_card(books, out.data["number"])
    assert not any("was made by" in w for w in card.card["warnings"]) and maker.ASKED == []
