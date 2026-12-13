"""A reconciliation counts the lines of every account merged into the bank account, as the other readers do.

The demo books hold 11,230.00 on 1100 Bank: the six payments of the demo history (2,800.00 + 2,100.00 +
1,800.00 + 1,400.00 + 2,130.00 + 1,000.00), and no opening. The owner adds 1110 Main Bank for the same bank,
records a starting figure of 1,000.00 on 1100 and a payment of 500.00 on 1100 on 20 Oct, then merges 1100 into
1110. 1110 now shows 1,000.00 + 11,230.00 + 500.00 = 12,730.00.

October, the first reconciliation of 1110: start 1,000.00 (the starting figure on 1100), books total
11,230.00 + 500.00 = +11,730.00 over 7 lines, closing 12,730.00, difference 0.00, and statement line 1 (500.00)
matches the payment on 1100.

November: a cheque of 540.00 dated 30 Oct is recorded after the October run on 1150 Old Savings, a second
bank account in the books for the same bank, which is then merged into 1110; a payment of 360.00 on 12 Nov
goes to 1110. Start 12,730.00 (the October closing), books total 540.00 + 360.00 = +900.00 over 2 lines,
closing 13,630.00, difference 0.00; the cheque on 1150 matches statement line 1 (cleared 2 Nov).
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx

OCT_CSV = "date,amount,description,reference\n2026-10-20,500.00,Pied Piper,PP-1020\n"
NOV_CSV = ("date,amount,description,reference\n"
           "2026-11-02,540.00,Wayne Enterprises cheque,CHQ-1030\n"
           "2026-11-12,360.00,Initech,IN-1112\n")


def _card(engine, owner, action, fields) -> dict:
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    return card


def _approve(engine, owner, card) -> dict:
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _done(engine, owner, action, fields) -> dict:
    return _approve(engine, owner, _card(engine, owner, action, fields))


def _rows(card) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).append(row["value"])
    return out


def _books_ref(engine, account: str, day: str) -> str:
    """The books line ref ("seq.line") of the one line on the account dated that day."""
    le, p, a = m.ledger_entry, m.posting, m.account
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        rows = conn.execute(select(p.c.seq, le.c.line_no).join(p, p.c.id == le.c.posting_id).join(
            a, a.c.id == le.c.account_id).where(
            le.c.company_id == ctx.company_id, a.c.number == account,
            p.c.posting_date == date.fromisoformat(day))).all()
    assert len(rows) == 1, rows
    return f"{rows[0].seq}.{rows[0].line_no}"


def test_reconcile_reads_the_lines_of_merged_accounts(engine, monkeypatch):
    owner = door.person(engine)
    added = _done(engine, owner, "add_bank_account", {"name": "Main Bank"})
    assert "1110 Main Bank" in added["text"], added
    _done(engine, owner, "record_opening_position", {"bank_lines": [{"account": "1100", "amount": "1000.00"}]})
    _done(engine, owner, "record_payment", {
        "customer": "Pied Piper", "amount": "500.00", "date": "2026-10-20", "account": "1100",
        "oldest_first": True})
    paid_ref = _books_ref(engine, "1100", "2026-10-20")
    merge = _card(engine, owner, "merge_accounts", {"source": "1100", "target": "1110"})
    assert _rows(merge)["Result"] == ["1110 Main Bank will show 12,730.00"], merge["rows"]
    _approve(engine, owner, merge)
    _done(engine, owner, "import_statement", {"account": "1110", "file_name": "october.csv", "content": OCT_CSV})

    # October: the first run reads the starting figure and every line of 1100 on 1110.
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-03")
    explained = door.act(engine, "explain_difference", {
        "account": "1110", "statement": "october.csv", "closing_balance": "12730.00"}, owner)
    assert explained["kind"] == "read", explained
    data = explained["data"]
    assert (data["start"], data["books_total"], data["closing"], data["difference"], data["unmatched"]) == (
        "1000.00", "11730.00", "12730.00", "0.00", []), data
    assert ("2026-10-20", "500.00") in [(c["date"], c["amount"]) for c in data["candidates"]], data["candidates"]
    card = _card(engine, owner, "reconcile_account", {
        "account": "1110", "statement": "october.csv", "statement_date": "2026-10-31",
        "closing_balance": "12730.00"})
    rows = _rows(card)
    assert rows["Start"] == ["1,000.00"], card["rows"]
    assert rows["Books total"] == ["+11,730.00, 7 lines"], card["rows"]
    assert rows["Statement total"] == ["+500.00, 1 line"], card["rows"]
    assert rows["Closing"] == ["12,730.00"], card["rows"]
    assert rows["Difference"] == ["0.00"], card["rows"]
    assert rows["Match"] == [f"Line 1 +500.00 with books line {paid_ref}, allocate 500.00"], card["rows"]
    assert "Unmatched" not in rows, card["rows"]
    posted = _approve(engine, owner, card)
    assert (posted["data"]["difference"], posted["data"]["unmatched"]) == ("0.00", 0), posted

    # November: a line entered after the October run and dated before it, on an account merged in later.
    _done(engine, owner, "add_account", {"name": "Old Savings", "parent": "1000", "number": "1150"})
    _done(engine, owner, "change_account", {"account": "1150", "role": "bank"})
    _done(engine, owner, "record_payment", {
        "customer": "Wayne Enterprises", "amount": "540.00", "date": "2026-10-30", "account": "1150",
        "oldest_first": True})
    cheque_ref = _books_ref(engine, "1150", "2026-10-30")
    _done(engine, owner, "merge_accounts", {"source": "1150", "target": "1110"})
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-02")
    _done(engine, owner, "record_payment", {
        "customer": "Initech", "amount": "360.00", "date": "2026-11-12", "account": "1110"})
    initech_ref = _books_ref(engine, "1110", "2026-11-12")
    _done(engine, owner, "import_statement", {"account": "1110", "file_name": "november.csv", "content": NOV_CSV})
    card = _card(engine, owner, "reconcile_account", {
        "account": "1110", "statement": "november.csv", "statement_date": "2026-11-30",
        "closing_balance": "13630.00"})
    rows = _rows(card)
    assert rows["Start"] == ["12,730.00"], card["rows"]
    assert rows["Books total"] == ["+900.00, 2 lines"], card["rows"]
    assert rows["Statement total"] == ["+900.00, 2 lines"], card["rows"]
    assert rows["Difference"] == ["0.00"], card["rows"]
    assert rows["Match"] == [f"Line 1 +540.00 with books line {cheque_ref}, allocate 540.00",
                             f"Line 2 +360.00 with books line {initech_ref}, allocate 360.00"], card["rows"]
    assert "Unmatched" not in rows, card["rows"]
    posted = _approve(engine, owner, card)
    assert (posted["data"]["difference"], posted["data"]["unmatched"]) == ("0.00", 0), posted
