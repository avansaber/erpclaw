"""Undo a document, then do the next thing a person does with it, on the demo books (Stark Manufacturing, USD).

One flow through the door, played on the business days a person would play it:

1. A credit note undone later still stands on a statement to a day before the undo. A statement of the month of
   the undo opens with it and shows the undo as a row of its own; a statement over both days shows neither. After
   the undo the person credits again and takes the payment, and the statement closes at zero.
2. A customer payment entered by mistake and undone is no match candidate of the bank statement any more: only
   standing entries are offered. The person records the payment again for the right customer, and the reconcile
   matches the line to that one.
3. An undo is refused while an account of the entry is merged or archived, or a tag of it is frozen: the refusal
   names the account (merged into which account, on which day, or archived) or the tag and its state, and says the
   way on, a correcting journal entry by hand. That journal then posts.
4. A taxed credit note undone gives its tax back to the invoice: the person credits the line again and the new note
   takes the tax back once more. A refund paired with a bank line of a closed statement and then undone leaves
   the statement closed and the pair as it was: the undo waits on the list.

Every expected figure is worked by hand from the demo's documents: Pied Piper owes 2,050.00 (9 Jun) and 1,120.00
(15 Sep, 40 Copper Wire at 28.00); a credit note of 10 Copper Wire is 280.00.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select

from erpclaw_bank import tables as bank_tables
from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_sales import tables as sales_tables
from erpclaw_sales.report_reads import OpenInvoicesIn, open_invoices_fn


def _play(engine, owner, action, fields, day, monkeypatch):
    """One approved card on the given business day; the test fails otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(engine, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _read(engine, owner, action, fields, day, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    out = door.act(engine, action, dict(fields), owner)
    assert out["kind"] not in ("card", "refusal"), out
    return out


def _refused(engine, owner, action, fields, day, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    out = door.act(engine, action, dict(fields), owner)
    assert out["kind"] == "refusal", out
    return out


def _invoice_number(engine, customer, day):
    with engine.connect() as conn:
        return conn.execute(select(sales_tables.invoice.c.number).join(
            m.party, m.party.c.id == sales_tables.invoice.c.customer_id).where(
            m.party.c.name == customer, sales_tables.invoice.c.posting_date == date.fromisoformat(day))).scalar_one()


def _statement(engine, owner, start, end, monkeypatch, day="2026-11-25"):
    """The statement's opening, (date, number, amount) rows and closing."""
    data = _read(engine, owner, "get_customer_statement",
                 {"customer": "Pied Piper", "from": start, "to": end}, day, monkeypatch)["data"]
    rows = [(r["date"], r["number"], Decimal(r["amount"])) for r in data["rows"]]
    return Decimal(data["opening"]), rows, Decimal(data["closing"])


def _bank_refs(engine, voucher_type, voucher_id):
    """The books line refs (posting seq and line number) a voucher's posting holds on 1100 Bank."""
    p, le, a = m.posting, m.ledger_entry, m.account
    with engine.connect() as conn:
        rows = conn.execute(select(p.c.seq, le.c.line_no).join(le, le.c.posting_id == p.c.id).join(
            a, a.c.id == le.c.account_id).where(
            p.c.voucher_type == voucher_type, p.c.voucher_id == voucher_id, a.c.number == "1100")).all()
    return [f"{seq}.{line}" for seq, line in rows]


def _aged(engine, customer, as_of):
    """What aged receivables say the customer owed on the day."""
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        party = conn.execute(select(m.party.c.id).where(m.party.c.name == customer)).scalar_one()
        out = open_invoices_fn(ctx, OpenInvoicesIn(as_of=as_of, customer_id=party))
    return sum((Decimal(r["outstanding"]) for r in out["invoices"]), Decimal(0))


def _payment_id(engine, number):
    with engine.connect() as conn:
        return conn.execute(select(sales_tables.payment.c.id).where(
            sales_tables.payment.c.number == number)).scalar_one()


def _matches(card):
    return [row["value"] for row in card["rows"] if row["label"] == "Pair"]


def test_a_credit_note_undone_later_stands_before_its_undo_and_the_customer_pays_after(engine, monkeypatch):
    """Point 1 of the money paths: the statement to a past day; undo, then credit again and pay."""
    owner = door.person(engine)
    early, late = _invoice_number(engine, "Pied Piper", "2026-06-09"), _invoice_number(engine, "Pied Piper",
                                                                                         "2026-09-15")
    _, posted = _play(engine, owner, "create_credit_note",
                      {"invoice": late, "items": [{"item": "Copper Wire", "quantity": "10"}]},
                      "2026-10-20", monkeypatch)
    note = posted["data"]["number"]
    _play(engine, owner, "reverse_credit_note", {"credit_note": note}, "2026-11-10", monkeypatch)

    # To the end of October the credit note stood: the statement shows it, as the ledger and aged receivables do.
    opening, rows, closing = _statement(engine, owner, "2026-06-01", "2026-10-31", monkeypatch)
    assert opening == Decimal("0.00")
    assert rows == [("2026-06-09", early, Decimal("2050.00")), ("2026-09-15", late, Decimal("1120.00")),
                    ("2026-10-20", note, Decimal("-280.00"))]
    assert closing == Decimal("2890.00")
    assert _aged(engine, "Pied Piper", date(2026, 10, 31)) == Decimal("2890.00")

    # November opens with it and shows its undo on the day of the undo.
    opening, rows, closing = _statement(engine, owner, "2026-11-01", "2026-11-30", monkeypatch)
    assert opening == Decimal("2890.00")
    assert rows == [("2026-11-10", f"{note} undone", Decimal("280.00"))]
    assert closing == Decimal("3170.00")

    # Over both days the note and its undo leave the statement together.
    opening, rows, closing = _statement(engine, owner, "2026-06-01", "2026-11-30", monkeypatch)
    assert rows == [("2026-06-09", early, Decimal("2050.00")), ("2026-09-15", late, Decimal("1120.00"))]
    assert closing == Decimal("3170.00")

    # Undo, then act again: credit the 10 again, then take the payment of what is left.
    _, posted = _play(engine, owner, "create_credit_note",
                      {"invoice": late, "items": [{"item": "Copper Wire", "quantity": "10"}]},
                      "2026-11-12", monkeypatch)
    again = posted["data"]["number"]
    _, paid = _play(engine, owner, "record_payment",
                    {"customer": "Pied Piper", "amount": "2890.00", "date": "2026-11-20", "account": "1100",
                     "oldest_first": True},
                    "2026-11-20", monkeypatch)
    opening, rows, closing = _statement(engine, owner, "2026-11-01", "2026-11-30", monkeypatch)
    assert opening == Decimal("2890.00")
    assert rows == [("2026-11-10", f"{note} undone", Decimal("280.00")),
                    ("2026-11-12", again, Decimal("-280.00")),
                    ("2026-11-20", paid["data"]["number"], Decimal("-2890.00"))]
    assert closing == Decimal("0.00")
    # The statement to the day before the undo is as it was.
    assert _statement(engine, owner, "2026-06-01", "2026-10-31", monkeypatch)[2] == Decimal("2890.00")


def test_an_undone_payment_is_no_match_candidate_and_the_payment_recorded_again_matches(engine, monkeypatch):
    """Point 4 of the money paths: an undone payment and its undo pair only together; the bank shows one of them, so
    the card pairs neither and names the undone payment. Undo, then pay and match."""
    owner = door.person(engine)
    _, wrong = _play(engine, owner, "record_payment",
                     {"customer": "Hooli", "amount": "1000.00", "date": "2026-11-05", "account": "1100"},
                     "2026-11-05", monkeypatch)
    wrong_id = _payment_id(engine, wrong["data"]["number"])
    _play(engine, owner, "reverse_payment",
          {"payment": wrong["data"]["number"], "date": "2026-11-06", "reason": "Entered by mistake"},
          "2026-11-06", monkeypatch)
    _play(engine, owner, "import_statement",
          {"account": "1100", "file_name": "november.csv",
           "content": "date,amount,description,reference\n2026-11-05,1000.00,Wayne Enterprises,WE-77\n"},
          "2026-11-30", monkeypatch)
    reconcile = {"account": "1100", "statement": "november.csv", "statement_date": "2026-11-30",
                 "closing_balance": "1000.00"}

    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-30")
    card = door.act(engine, "reconcile_account", dict(reconcile), owner)
    assert card["kind"] == "card", card
    undone_refs = _bank_refs(engine, "sales_payment", wrong_id) + _bank_refs(
        engine, "sales_payment:reversal", wrong_id)
    assert len(undone_refs) == 2
    assert _matches(card) == [], card["rows"]
    unmatched = [row["value"] for row in card["rows"] if row["label"] == "Open line"]
    assert [row for row in unmatched if row.endswith(  # among what the books have of this amount
        " +1,000.00 was undone. If the bank paid it, record it again, then pair it. If the bank gives the money "
        "back, pair line 1 with it")] == [f"{wrong['data']['number']} +1,000.00 was undone. If the bank paid it, "
                                          "record it again, then pair it. If the bank gives the money back, pair "
                                          "line 1 with it"], unmatched
    door.decline(engine, card["card_id"], owner)

    # Undo, then act again: the payment is recorded for the right customer, and the line matches it.
    _, right = _play(engine, owner, "record_payment",
                     {"customer": "Wayne Enterprises", "amount": "1000.00", "date": "2026-11-05", "account": "1100",
                      "oldest_first": True},
                     "2026-11-30", monkeypatch)
    right_refs = _bank_refs(engine, "sales_payment", _payment_id(engine, right["data"]["number"]))
    card, _ = _play(engine, owner, "reconcile_account", reconcile, "2026-11-30", monkeypatch)
    matches = _matches(card)
    assert len(matches) == 1 and matches[0].endswith(f" ({right_refs[0]})"), matches
    with engine.connect() as conn:
        links = conn.execute(select(bank_tables.link.c.posting_id)).scalars().all()
        right_posting = conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == "sales_payment",
            m.posting.c.voucher_id == _payment_id(engine, right["data"]["number"]))).scalar_one()
    assert links == [right_posting]


def _merged_on(engine, number):
    """The day the merge of an account was recorded, as the refusal names it."""
    with engine.connect() as conn:
        account_id = conn.execute(select(m.account.c.id).where(m.account.c.number == number)).scalar_one()
        at: datetime = conn.execute(select(m.audit_log.c.at).where(
            m.audit_log.c.action == "merge_accounts", m.audit_log.c.document_id == account_id)).scalar_one()
        zone = conn.execute(select(m.company.c.time_zone)).scalar_one()
    return at.astimezone(ZoneInfo(zone)).date() if zone else at.date()


def test_an_undo_after_a_merge_an_archive_or_a_frozen_tag_says_which_and_the_way_on(engine, monkeypatch):
    """Point 5 of the money paths: the refusal stays, with words that name the account or the tag, its state and the
    way on; the correcting journal by hand then posts."""
    owner = door.person(engine)
    day = "2026-11-17"
    _play(engine, owner, "add_dimension_kind", {"name": "Department"}, day, monkeypatch)
    _play(engine, owner, "add_dimension_value", {"kind": "Department", "name": "Ops"}, day, monkeypatch)
    _, phone = _play(engine, owner, "record_journal", {"date": "2026-11-10", "memo": "Phone bill", "lines": [
        {"account": "6210", "debit": "80.00"}, {"account": "1100", "credit": "80.00"}]}, day, monkeypatch)
    _, supplies = _play(engine, owner, "record_journal", {"date": "2026-11-10", "memo": "Paper", "lines": [
        {"account": "6300", "debit": "45.00"}, {"account": "1100", "credit": "45.00"}]}, day, monkeypatch)
    _, tagged = _play(engine, owner, "record_journal", {"date": "2026-11-10", "memo": "Ops rent", "lines": [
        {"account": "6100", "debit": "300.00", "dimensions": {"Department": "Ops"}},
        {"account": "1100", "credit": "300.00"}]}, day, monkeypatch)

    _play(engine, owner, "merge_accounts", {"source": "6210", "target": "6200"}, day, monkeypatch)
    _play(engine, owner, "change_account", {"account": "6300", "archived": True}, day, monkeypatch)
    _play(engine, owner, "freeze_dimension_value", {"kind": "Department", "value": "Ops"}, day, monkeypatch)

    merged = _refused(engine, owner, "reverse_journal", {"journal": phone["data"]["number"]}, day, monkeypatch)
    assert merged["code"] == "frozen_account", merged
    when = _merged_on(engine, "6210")
    assert f"6210 Phone is merged into 6200 Electricity on {when:%d %b %Y}" in merged["text"], merged["text"]
    assert "An undo posts the exact mirror of the original lines" in merged["text"], merged["text"]
    assert "record a journal entry by hand" in merged["text"], merged["text"]

    archived = _refused(engine, owner, "reverse_journal", {"journal": supplies["data"]["number"]}, day, monkeypatch)
    assert archived["code"] == "frozen_account", archived
    assert "6300 Office Supplies is archived" in archived["text"], archived["text"]
    assert "record a journal entry by hand" in archived["text"], archived["text"]

    frozen = _refused(engine, owner, "reverse_journal", {"journal": tagged["data"]["number"]}, day, monkeypatch)
    assert frozen["code"] == "dimension_value_frozen", frozen
    assert "The Department tag Ops is frozen" in frozen["text"], frozen["text"]
    assert "record a journal entry by hand" in frozen["text"], frozen["text"]

    # Undo, then act again: the way on the words give posts, on the account the merge left live.
    _play(engine, owner, "record_journal", {"date": day, "memo": "Corrects the phone bill", "lines": [
        {"account": "1100", "debit": "80.00"}, {"account": "6200", "credit": "80.00"}]}, day, monkeypatch)
    # The refusal fails closed: nothing of the three undos reached the books.
    with engine.connect() as conn:
        assert conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == "journal:reversal")).first() is None


def _total(engine, table, number):
    with engine.connect() as conn:
        return conn.execute(select(table.c.total).where(table.c.number == number)).scalar_one()


def _bank_state(engine):
    """The statement's status, its lines' statuses, and the voucher type each bank line link holds."""
    st, line, link, p = bank_tables.statement, bank_tables.statement_line, bank_tables.link, m.posting
    with engine.connect() as conn:
        status = conn.execute(select(st.c.status)).scalar_one()
        lines = conn.execute(select(line.c.status).order_by(line.c.line_no)).scalars().all()
        linked = sorted(conn.execute(select(p.c.voucher_type, p.c.voucher_id).join(
            link, link.c.posting_id == p.c.id)).all())
    return status, lines, linked


def test_a_taxed_credit_undone_is_credited_again_with_its_tax_and_an_undone_refund_leaves_its_bank_line(
        engine, monkeypatch):
    """Undo, then act again on a credit and on a refund: the tax comes back with the second credit note; the bank
    line of an undone refund stays paired and its closed statement stays closed."""
    owner = door.person(engine)
    _play(engine, owner, "add_tax_rate", {"name": "VAT10", "kind": "sale", "rate": "10"}, "2026-10-01", monkeypatch)
    _, posted = _play(engine, owner, "create_invoice", {"customer": "Hooli", "items": [
        {"item": "Copper Wire", "quantity": "10", "rate": "28.00", "taxes": ["VAT10"]}]}, "2026-10-05", monkeypatch)
    invoice = posted["data"]["number"]
    credit = {"invoice": invoice, "items": [{"item": "Copper Wire", "quantity": "10"}]}
    _, first = _play(engine, owner, "create_credit_note", credit, "2026-10-20", monkeypatch)
    # 10 x 28.00 = 280.00, and 10% tax 28.00: 308.00 back.
    assert _total(engine, sales_tables.credit_note, first["data"]["number"]) == Decimal("308.00")
    _play(engine, owner, "reverse_credit_note", {"credit_note": first["data"]["number"]}, "2026-11-10", monkeypatch)
    assert _total(engine, sales_tables.invoice, invoice) == Decimal("308.00")
    _, again = _play(engine, owner, "create_credit_note", credit, "2026-11-12", monkeypatch)
    assert _total(engine, sales_tables.credit_note, again["data"]["number"]) == Decimal("308.00")
    with engine.connect() as conn:
        outstanding, status = conn.execute(select(sales_tables.invoice.c.outstanding, sales_tables.invoice.c.status)
                                           .where(sales_tables.invoice.c.number == invoice)).one()
    assert (outstanding, status) == (Decimal("0.00"), "credited")

    # The refund: Hooli pays 200.00 on account and gets it back; the bank statement shows both.
    _, paid = _play(engine, owner, "record_payment",
                    {"customer": "Hooli", "amount": "200.00", "date": "2026-11-13", "account": "1100"},
                    "2026-11-13", monkeypatch)
    refund = {"customer": "Hooli", "amount": "200.00", "account": "1100", "date": "2026-11-14"}
    _, refunded = _play(engine, owner, "refund_customer", refund, "2026-11-14", monkeypatch)
    _play(engine, owner, "import_statement",
          {"account": "1100", "file_name": "november.csv",
           "content": "date,amount,description,reference\n2026-11-13,200.00,Hooli,H-1\n"
                      "2026-11-14,-200.00,Refund Hooli,H-2\n"},
          "2026-11-30", monkeypatch)
    # The bank's closing balance is what the books hold on 1100 to the day: every other demo line clears.
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        closing = ledger.balance(ctx, ledger.account_by_number(ctx, "1100")["id"], date(2026, 11, 30))
    reconcile = {"account": "1100", "statement": "november.csv", "statement_date": "2026-11-30",
                 "closing_balance": format(closing, "f")}
    _play(engine, owner, "reconcile_account", reconcile, "2026-11-30", monkeypatch)
    paid_id = _payment_id(engine, paid["data"]["number"])
    with engine.connect() as conn:
        refund_id = conn.execute(select(sales_tables.refund.c.id).where(
            sales_tables.refund.c.number == refunded["data"]["number"])).scalar_one()
    assert _bank_state(engine) == ("reconciled", ["matched", "matched"],
                                   sorted([("sales_payment", paid_id), ("sales_refund", refund_id)]))

    before = _bank_state(engine)
    _play(engine, owner, "reverse_refund", {"refund": refunded["data"]["number"]}, "2026-11-30", monkeypatch)
    # A closing counts both lines: the undo changes no closing, so the pair and the statement stay.
    assert _bank_state(engine) == before
    with engine.connect() as conn:
        assert conn.execute(select(bank_tables.run.c.id)).all() != []
    # Act again: the refund paid again is a new line of the books. It takes no pair from the closed line.
    _play(engine, owner, "refund_customer", refund, "2026-11-30", monkeypatch)
    assert _bank_state(engine) == before
