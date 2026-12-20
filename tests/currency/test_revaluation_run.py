"""Revalue open euro balances at the closing rate of 30 Nov 2026, with the reversal on 1 Dec and the lock."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError

from conftest import IS_SQLITE_RUN

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import new_id
from erpclaw_currency import tables as t

from revaluation_books import (CUSTOMER, SUPPLIER, account_balance, approve, build, card_text, close,
                               count_postings, posting_lines)


@pytest.fixture
def books(monkeypatch, tmp_path):
    eng, owner, invoice, bill = build(monkeypatch, tmp_path)
    try:
        yield eng, owner, invoice, bill
    finally:
        close(eng)


# The reversal's voucher type, 25 characters: with the ledger's longest reserved suffix, ":fx_reversal", it fits the
# 40 of the column. The name it had first, 29 characters, did not.
REVERSAL = "currency_revaluation_undo"
OLD_REVERSAL = "currency_revaluation_reversal"


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def _backstops(eng, posting_id: str, voucher_type: str) -> dict[str, str | None]:
    """The stored posting's party lines copied onto a new posting of the type, in a transaction rolled back: per
    account, the message the database's source backstop refuses the line with, or None where it admits it."""
    p, e = m.posting, m.ledger_entry
    out: dict[str, str | None] = {}
    with eng.connect() as conn:
        back = conn.execute(select(p).where(p.c.id == posting_id)).mappings().one()
        lines = conn.execute(select(e, m.account.c.number.label("account_number")).join(
            m.account, m.account.c.id == e.c.account_id).where(
            e.c.posting_id == back["id"], e.c.party_id.is_not(None)).order_by(e.c.line_no)).mappings().all()
        conn.rollback()
        trans = conn.begin()
        try:
            pid = new_id()
            seq = conn.execute(select(func.max(p.c.seq)).where(p.c.company_id == back["company_id"])).scalar_one()
            conn.execute(p.insert().values({**back, "id": pid, "seq": seq + 1, "voucher_type": voucher_type,
                                            "voucher_id": new_id(), "operation_key": new_id(),
                                            "reverses_posting_id": None}))
            for line in lines:
                row = {k: v for k, v in line.items() if k != "account_number"}
                try:
                    with conn.begin_nested():
                        conn.execute(e.insert().values({**row, "id": new_id(), "posting_id": pid}))
                    out[line["account_number"]] = None
                except DBAPIError as exc:
                    assert exc.orig.sqlstate == "23514", exc  # check_violation
                    out[line["account_number"]] = exc.orig.diag.message_primary
        finally:
            trans.rollback()
    return out


def test_revaluation_posts_to_unrealised_and_reverses(books):
    """The run, its reversal on the next day under `currency_revaluation_undo`, the balances, the stored rows and the
    lock; the receivable and the payable backstops admit the reversal's party lines under that type and
    refuse them under the old `currency_revaluation_reversal`."""
    eng, owner, _, _ = books
    card = door.act(eng, "revalue_open_balances", {"as_of": "2026-11-30"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows[CUSTOMER].startswith("+4.00 USD"), rows
    assert rows[SUPPLIER].startswith("+8.00 USD"), rows
    assert "432.00 to 436.00" in rows[CUSTOMER]
    assert "864.00 to 872.00" in rows[SUPPLIER]
    assert "This also locks the books through 30 Nov 2026." in card_text(card)
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    number = posted["data"]["number"]
    assert number.startswith("RV-")

    run = posting_lines(eng, "currency_revaluation")
    assert run == [
        ("2026-11-30", number, "1200", "debit 4.00", CUSTOMER),
        ("2026-11-30", number, "6820", "credit 4.00", None),
        ("2026-11-30", number, "6820", "debit 8.00", None),
        ("2026-11-30", number, "2100", "credit 8.00", SUPPLIER),
    ]
    back = posting_lines(eng, REVERSAL)
    assert back == [
        ("2026-12-01", number, "1200", "credit 4.00", CUSTOMER),
        ("2026-12-01", number, "6820", "debit 4.00", None),
        ("2026-12-01", number, "6820", "credit 8.00", None),
        ("2026-12-01", number, "2100", "debit 8.00", SUPPLIER),
    ]

    for day, receivable, payable in (("2026-11-30", "436.00", "872.00"), ("2026-12-01", "432.00", "864.00")):
        sheet = door.act(eng, "get_report", {"report": "balance_sheet", "as_of": day}, owner)
        assert sheet["kind"] == "read", sheet
        assert account_balance(eng, "1200", day) == Decimal(receivable)
        assert account_balance(eng, "2100", day) == -Decimal(payable)
        assert f"{receivable}" in sheet["text"] and f"{payable}" in sheet["text"], sheet["text"]

    with eng.connect() as conn:
        runs = conn.execute(select(t.currency_revaluation_run)).mappings().all()
        lines = conn.execute(select(t.currency_revaluation_line).order_by(
            t.currency_revaluation_line.c.line_no)).mappings().all()
        names = {r["id"]: r["name"] for r in conn.execute(select(m.party)).mappings()}
        posting_ids = {r["voucher_type"]: r["id"] for r in conn.execute(select(m.posting).where(
            m.posting.c.voucher_id == number)).mappings()}
        periods = conn.execute(select(m.fiscal_period.c.end_date, m.fiscal_period.c.status).order_by(
            m.fiscal_period.c.start_date)).all()
    assert len(runs) == 1
    assert (runs[0]["number"], runs[0]["as_of"].isoformat(), runs[0]["reversal_date"].isoformat()) == (
        number, "2026-11-30", "2026-12-01")
    assert runs[0]["posting_id"] == posting_ids["currency_revaluation"]
    assert runs[0]["reversal_posting_id"] == posting_ids[REVERSAL]
    got = [(names[r["party_id"]], r["currency"], str(r["foreign_balance"]), str(r["old_books"]),
            str(r["closing_rate"]), str(r["new_books"]), str(r["difference"])) for r in lines]
    assert got == [(CUSTOMER, "EUR", "400.00", "432.00", "1.09", "436.00", "4.00"),
                   (SUPPLIER, "EUR", "-800.00", "-864.00", "1.09", "-872.00", "-8.00")]
    assert all(r["posting_id"] == runs[0]["posting_id"] for r in lines)
    assert all(r["reversal_posting_id"] == runs[0]["reversal_posting_id"] for r in lines)
    assert [s for end, s in periods if end.isoformat() <= "2026-11-30"] == ["locked"] * 23
    assert [s for end, s in periods if end.isoformat() > "2026-11-30"] == ["open"] * (len(periods) - 23)

    # the two backstops, read on the stored reversal's own lines: the new name passes both, the old one neither
    assert len(REVERSAL + ":fx_reversal") <= m.posting.c.voucher_type.type.length < len(OLD_REVERSAL + ":fx_reversal")
    before = count_postings(eng)
    reversal = runs[0]["reversal_posting_id"]
    assert _backstops(eng, reversal, REVERSAL) == {"1200": None, "2100": None}
    if not IS_SQLITE_RUN:  # the source backstop is a database check there; file books guard it in the service
        assert _backstops(eng, reversal, OLD_REVERSAL) == {"1200": "receivable_source_not_allowed",
                                                           "2100": "payable_source_not_allowed"}
    assert count_postings(eng) == before


def test_a_second_run_as_of_the_same_date_posts_nothing(books, monkeypatch):
    eng, owner, _, _ = books
    approve(eng, owner, "revalue_open_balances", {"as_of": "2026-11-30"})
    before = count_postings(eng)
    again = door.act(eng, "revalue_open_balances", {"as_of": "2026-11-30"}, owner)
    assert (again["kind"], again["code"]) == ("refusal", "nothing_to_revalue"), again
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")
    late = door.act(eng, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Gearbox", "quantity": "1", "rate": "100.00"}],
        "currency": "EUR"}, owner)
    assert (late["kind"], late["code"]) == ("refusal", "period_closed"), late
    # the books hold fiscal years through 2027, so the last day of 2027 is a period end with no next year; today
    # is after it, since a day in the future is refused before this is asked
    monkeypatch.setenv("ERPCLAW_TODAY", "2028-01-10")
    year_end = door.act(eng, "revalue_open_balances", {"as_of": "2027-12-31"}, owner)
    assert (year_end["kind"], year_end["code"]) == ("refusal", "no_period"), year_end
    assert count_postings(eng) == before


def test_a_zero_foreign_balance_is_left_alone(books, monkeypatch):
    eng, owner, _, _ = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")
    approve(eng, owner, "pay_supplier", {"supplier": SUPPLIER, "amount": "800.00", "currency": "EUR",
                                         "rate": "1.08", "date": "2026-11-25"})
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-10")
    card, posted = approve(eng, owner, "revalue_open_balances", {"as_of": "2026-11-30"})
    assert SUPPLIER not in _rows(card)
    number = posted["data"]["number"]
    assert posting_lines(eng, "currency_revaluation") == [
        ("2026-11-30", number, "1200", "debit 4.00", CUSTOMER),
        ("2026-11-30", number, "6820", "credit 4.00", None)]
    assert posting_lines(eng, REVERSAL) == [
        ("2026-12-01", number, "1200", "credit 4.00", CUSTOMER),
        ("2026-12-01", number, "6820", "debit 4.00", None)]


def test_a_date_that_ends_no_period_is_refused(books):
    eng, owner, _, _ = books
    out = door.act(eng, "revalue_open_balances", {"as_of": "2026-11-29"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "freeze_not_period_end"), out
    assert out["text"] == ("The books freeze through the end of a period: through 30 November 2026, the end "
                              "of that period, or through 31 October 2026.")


FUTURE_WORDS = "{} is in the future; the books lock only through today or an earlier day."


def _december(eng) -> list[str]:
    with eng.connect() as conn:
        return [s for start, s in conn.execute(select(m.fiscal_period.c.start_date, m.fiscal_period.c.status))
                if start.isoformat() >= "2026-12-01"]


def test_a_future_date_is_refused_as_lock_periods_refuses_it(books, monkeypatch):
    """Today is 10 Dec 2026. A run as of 31 Dec 2026 would post its reversal on 1 Jan 2027 and lock December
    with three weeks still to come, and no action unlocks a period: it is refused with the code and the words of
    `lock_periods`, before any other check, and nothing is posted or locked. A day that ends no period offers only
    period ends that have passed, as `lock_periods` does. A period end that is today is not in the future."""
    eng, owner, _, _ = books
    before = count_postings(eng)
    for as_of, words in (("2026-12-31", "31 Dec 2026"), ("2027-01-15", "15 Jan 2027"), ("2027-12-31", "31 Dec 2027")):
        out = door.act(eng, "revalue_open_balances", {"as_of": as_of}, owner)
        assert (out["kind"], out.get("code"), out.get("text")) == (
            "refusal", "future_date", FUTURE_WORDS.format(words)), out
        same = door.act(eng, "lock_periods", {"through": as_of}, owner)
        assert (same["code"], same["text"]) == (out["code"], out["text"]), same

    # a past day of December: December ends after today, so only November's end is offered
    out = door.act(eng, "revalue_open_balances", {"as_of": "2026-12-05"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "freeze_not_period_end"), out
    assert out["text"] == "The books freeze through the end of a period: through 30 November 2026."
    assert door.act(eng, "lock_periods", {"through": "2026-12-05"}, owner)["text"] == out["text"]

    assert count_postings(eng) == before
    assert _december(eng) == ["open"] * 13  # December 2026 and every month of 2027
    _, posted = approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Gearbox", "quantity": "1", "rate": "100.00"}], "currency": "EUR"})
    assert posted["data"]["number"]

    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-30")
    today = door.act(eng, "revalue_open_balances", {"as_of": "2026-11-30"}, owner)
    assert today["kind"] == "card", today
    assert "This also locks the books through 30 Nov 2026." in card_text(today)


def test_no_stored_rate_is_refused_with_the_rate_card(books):
    eng, owner, _, _ = books
    out = door.act(eng, "revalue_open_balances", {"as_of": "2026-10-31"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "nothing_to_revalue"), out
