"""A quote whose invoice is cancelled can be converted again.

`convert_estimate` sets the quote to ordered with a link to its invoice. When
that invoice is cancelled, `cancel_invoice` gives the quote back in the same
transaction, through the quotes plugin's service: the quote is open again with
its link cleared, so `convert_estimate` and `change_estimate` take it again
(only submitted documents count). The database allows exactly this
one backward move, only while the linked invoice is cancelled in the same
transaction; a quote whose invoice stands stays frozen. History stays: the
record of each conversion (`sales_estimate_conversion`, sq_0002: the quote,
the invoice, the time; append-only) still names the quote and the cancelled
invoice, a second conversion adds a second row, and the audit log records the
move (`reopen_estimate`).

Also: `get_estimate` of an ordered quote names its
invoice, and the quote choices of a refusal are at most 10 (the rule of
purchases' `find_bill`: the matching ones, else the 10 newest).
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from erpclaw_core import db, door, setup
from erpclaw_core.migrate import applied_revisions, upgrade
from erpclaw_core import models as m
from conftest import IS_SQLITE_RUN
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_sales import tables as t
from erpclaw_sales_quotes import tables as q

from conftest import drop_everything, empty_books

EST = "EST-2026-00001"


def _play(eng, owner, action, fields, day, monkeypatch):
    """One approved card on the given business day."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    """Stark Manufacturing in USD, two customers, two service items (refit at 2000.00, Copper Wire at 28.00).
    Today is 2026-11-17."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Stark Manufacturing", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              "2025-01-01", monkeypatch)
        for name in ("Bright Dental", "Hooli"):
            _play(eng, owner, "add_customer", {"name": name}, "2025-01-01", monkeypatch)
        for name, price in (("refit", "2000.00"), ("Copper Wire", "28.00")):
            _play(eng, owner, "add_item",
                  {"name": name, "price": price, "unit": "each", "kind": "service"},
                  "2025-01-01", monkeypatch)
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-17")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _quote(eng, owner, monkeypatch, customer="Bright Dental", quantity="1"):
    return _play(eng, owner, "create_estimate",
                 {"customer": customer, "items": [{"item": "refit", "quantity": quantity}]},
                 "2026-11-17", monkeypatch)["data"]["number"]


def _convert(eng, owner, monkeypatch, number=EST, submit=True):
    return _play(eng, owner, "convert_estimate", {"estimate": number, "submit": submit},
                 "2026-11-20", monkeypatch)["data"]["number"]


def _cancel(eng, owner, monkeypatch, invoice):
    return _play(eng, owner, "cancel_invoice", {"invoice": invoice}, "2026-11-21", monkeypatch)


def _estimate(eng, number=EST):
    with eng.connect() as conn:
        return dict(conn.execute(select(q.estimate).where(q.estimate.c.number == number)).mappings().one())


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(t.invoice.c.number == number)).mappings().one())


def _audit(eng, action):
    with eng.connect() as conn:
        rows = conn.execute(select(m.audit_log).where(m.audit_log.c.action == action)
                            .order_by(m.audit_log.c.at)).mappings().all()
    return [{**dict(r), "detail": json.loads(r["detail"]) if r["detail"] else None} for r in rows]


def _update(eng, values: str, number=EST, **params):
    """A direct update of the quote, past the code: only the database's own rule stands in its way."""
    with eng.begin() as conn:
        conn.execute(text(f"UPDATE sales_estimate SET {values} WHERE number = :number"),
                     {"number": number, **params})


# 1. the fault: convert, cancel, convert again gives a second invoice

def test_convert_cancel_convert_again_gives_a_second_invoice(books, monkeypatch):
    eng, owner = books
    assert _quote(eng, owner, monkeypatch) == EST
    first = _convert(eng, owner, monkeypatch)
    assert (_estimate(eng)["status"], _estimate(eng)["converted_invoice_id"]) == ("ordered", _invoice(eng, first)["id"])

    _cancel(eng, owner, monkeypatch, first)
    assert _invoice(eng, first)["status"] == "cancelled"
    est = _estimate(eng)
    assert (est["status"], est["converted_invoice_id"]) == ("open", None)

    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-22")
    card = door.act(eng, "convert_estimate", {"estimate": EST}, owner)
    assert card["kind"] == "card", card  # main: refusal estimate_ordered, "Already converted to <the cancelled one>"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    second = posted["data"]["number"]
    assert second != first
    assert posted["data"] == {"number": second, "total": "2000.00"}
    assert posted["text"].startswith(f"Converted quote {EST} to invoice {second} for Bright Dental: 2,000.00 USD")
    est = _estimate(eng)
    assert (est["status"], est["converted_invoice_id"]) == ("ordered", _invoice(eng, second)["id"])
    assert _invoice(eng, first)["status"] == "cancelled"

    refused = door.act(eng, "convert_estimate", {"estimate": EST}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "estimate_ordered"), refused
    assert refused["text"] == f"Already converted to {second}."


def test_a_cancelled_draft_conversion_gives_the_quote_back_too(books, monkeypatch):
    eng, owner = books
    _quote(eng, owner, monkeypatch)
    draft = _convert(eng, owner, monkeypatch, submit=False)
    assert _invoice(eng, draft)["status"] == "draft"
    posted = _cancel(eng, owner, monkeypatch, draft)
    assert posted["text"].startswith(f"Cancelled draft {draft}"), posted
    est = _estimate(eng)
    assert (est["status"], est["converted_invoice_id"]) == ("open", None)
    again = _convert(eng, owner, monkeypatch)
    assert again != draft and _invoice(eng, again)["status"] == "submitted"


# 2. change_estimate after the cancel

def test_change_estimate_works_after_the_cancel(books, monkeypatch):
    eng, owner = books
    _quote(eng, owner, monkeypatch)
    first = _convert(eng, owner, monkeypatch)
    refused = door.act(eng, "change_estimate", {"estimate": EST, "items": [{"item": "refit", "quantity": "2"}]},
                       owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "estimate_ordered"), refused

    _cancel(eng, owner, monkeypatch, first)
    changed = _play(eng, owner, "change_estimate",
                    {"estimate": EST, "items": [{"item": "refit", "quantity": "1"},
                                                {"item": "Copper Wire", "quantity": "2"}]},
                    "2026-11-22", monkeypatch)
    assert changed["data"] == {"number": EST, "total": "2056.00"}, changed
    est = _estimate(eng)
    assert (est["status"], est["converted_invoice_id"], str(est["total"])) == ("open", None, "2056.00")
    second = _convert(eng, owner, monkeypatch)
    assert _invoice(eng, second)["total"] == _estimate(eng)["total"]


# 3. a quote whose invoice is not cancelled stays frozen

@pytest.mark.postgres_only("database triggers")
def test_a_quote_whose_invoice_stands_stays_frozen(books, monkeypatch):
    eng, owner = books
    _quote(eng, owner, monkeypatch)
    first = _convert(eng, owner, monkeypatch)
    linked = _invoice(eng, first)["id"]
    other = _play(eng, owner, "create_invoice",
                  {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
                  "2026-11-20", monkeypatch)["data"]["number"]
    tries = {
        "open with the link cleared": "status = 'open', converted_invoice_id = NULL",
        "open with the link kept": "status = 'open'",
        "a new link": "converted_invoice_id = :other",
    }
    for what, values in tries.items():
        with pytest.raises(DBAPIError) as caught:
            _update(eng, values, other=_invoice(eng, other)["id"])
        assert "sales_estimate" in str(caught.value.orig), (what, caught.value)
        est = _estimate(eng)
        assert (est["status"], est["converted_invoice_id"]) == ("ordered", linked), what
    refused = door.act(eng, "convert_estimate", {"estimate": EST}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "estimate_ordered"), refused
    assert refused["text"] == f"Already converted to {first}."


@pytest.mark.postgres_only("database triggers")
def test_after_the_cancel_the_backward_move_needs_that_cancel_in_the_same_transaction(books, monkeypatch):
    """An invoice cancelled in an earlier transaction does not unfreeze a quote linked to it, and the move
    back clears the link and keeps every other column."""
    eng, owner = books
    _quote(eng, owner, monkeypatch)
    plain = _play(eng, owner, "create_invoice",
                  {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
                  "2026-11-20", monkeypatch)["data"]["number"]
    _cancel(eng, owner, monkeypatch, plain)  # no quote is linked to it: nothing reopens
    assert _audit(eng, "reopen_estimate") == []
    plain_id = _invoice(eng, plain)["id"]
    _update(eng, "status = 'ordered', converted_invoice_id = :inv", inv=plain_id)  # the forward move: allowed
    assert (_estimate(eng)["status"], _estimate(eng)["converted_invoice_id"]) == ("ordered", plain_id)
    for values in ("status = 'open', converted_invoice_id = NULL",
                   "status = 'open', converted_invoice_id = NULL, total = '1.00'",
                   "status = 'lost', converted_invoice_id = NULL"):
        with pytest.raises(DBAPIError) as caught:
            _update(eng, values)
        assert "sales_estimate" in str(caught.value.orig), (values, caught.value)
    assert (_estimate(eng)["status"], _estimate(eng)["converted_invoice_id"]) == ("ordered", plain_id)


def test_the_cancel_gives_back_only_the_quote_linked_to_its_invoice(books, monkeypatch):
    eng, owner = books
    _quote(eng, owner, monkeypatch)
    two = _quote(eng, owner, monkeypatch, customer="Hooli", quantity="2")
    first = _convert(eng, owner, monkeypatch)
    second = _convert(eng, owner, monkeypatch, number=two)
    _cancel(eng, owner, monkeypatch, first)
    assert (_estimate(eng)["status"], _estimate(eng)["converted_invoice_id"]) == ("open", None)
    est2 = _estimate(eng, two)
    assert (est2["status"], est2["converted_invoice_id"]) == ("ordered", _invoice(eng, second)["id"])


def test_no_tool_reopens_a_quote_and_the_service_runs_only_in_a_commit(books, monkeypatch):
    eng, owner = books
    _quote(eng, owner, monkeypatch)
    first = _convert(eng, owner, monkeypatch)
    # no contract of the sales apps (sales, sales documents, quotes), and none that names a quote or an
    # estimate, reopens one; a reopening of another record (a bank statement) is not this rule
    assert not [c.name for c in REGISTRY.contracts.values()
                if "reopen" in c.name
                and (str(c.plugin).startswith("sales") or "estimate" in c.name or "quote" in c.name)]
    inv = _invoice(eng, first)
    with eng.connect() as conn:
        with pytest.raises(Refusal) as caught:
            call_service(company_ctx(conn), "sales", "sales_quotes.reopen_estimate",
                         {"invoice_id": inv["id"], "invoice_number": inv["number"]})
    assert caught.value.code == "service_outside_commit"
    assert _estimate(eng)["status"] == "ordered"


# 4. the read-back of convert_by_key, and the cancelled invoice still names its quote

def test_convert_by_key_reads_back_both_conversions_after_the_cancel(books, monkeypatch):
    eng, owner = books
    _quote(eng, owner, monkeypatch)
    first = _convert(eng, owner, monkeypatch)
    contract = REGISTRY.contracts["convert_estimate"]
    key1 = _invoice(eng, first)["operation_key"]
    with eng.connect() as conn:
        before = contract.find_by_operation_key(company_ctx(conn), key1)
    assert before is not None and before.text.startswith(f"Converted quote {EST} to invoice {first} ")

    _cancel(eng, owner, monkeypatch, first)
    with eng.connect() as conn:
        after = contract.find_by_operation_key(company_ctx(conn), key1)
    assert after is not None, "the first conversion's read-back is lost with the cleared link"
    assert after.text == before.text and after.data == before.data == {"number": first, "total": "2000.00"}

    second = _convert(eng, owner, monkeypatch)
    key2 = _invoice(eng, second)["operation_key"]
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        again1, again2 = contract.find_by_operation_key(ctx, key1), contract.find_by_operation_key(ctx, key2)
        assert contract.find_by_operation_key(ctx, "no-such-key") is None
    assert again1.text == before.text
    assert again2.text.startswith(f"Converted quote {EST} to invoice {second} ")
    assert again2.data == {"number": second, "total": "2000.00"}


def test_the_cancelled_invoice_still_names_its_quote(books, monkeypatch):
    eng, owner = books
    _quote(eng, owner, monkeypatch)
    first = _convert(eng, owner, monkeypatch)
    _cancel(eng, owner, monkeypatch, first)
    second = _convert(eng, owner, monkeypatch)
    inv1, inv2 = _invoice(eng, first), _invoice(eng, second)
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        found1 = call_service(ctx, "sales", "sales_quotes.invoice_estimate",
                              {"invoice_id": inv1["id"], "invoice_number": inv1["number"]})
        found2 = call_service(ctx, "sales", "sales_quotes.invoice_estimate",
                              {"invoice_id": inv2["id"], "invoice_number": inv2["number"]})
        none = call_service(ctx, "sales", "sales_quotes.invoice_estimate",
                            {"invoice_id": "no-such-invoice", "invoice_number": "INV-2026-99999"})
    assert found1 == {"number": EST, "ordered": False}
    assert found2 == {"number": EST, "ordered": True}
    assert none == {"number": None, "ordered": False}
    est = _estimate(eng)
    conversions = _audit(eng, "mark_ordered")  # the record of each conversion: quote and invoice, never deleted
    assert [(r["document_type"], r["document_id"], r["detail"]) for r in conversions] == [
        ("sales_estimate", est["id"], {"number": EST, "invoice": inv1["id"]}),
        ("sales_estimate", est["id"], {"number": EST, "invoice": inv2["id"]})]


# 5. the audit row of the move

def test_the_audit_log_records_the_move(books, monkeypatch):
    eng, owner = books
    _quote(eng, owner, monkeypatch)
    first = _convert(eng, owner, monkeypatch)
    assert _audit(eng, "reopen_estimate") == []
    _cancel(eng, owner, monkeypatch, first)
    inv, est = _invoice(eng, first), _estimate(eng)
    (moved,) = _audit(eng, "reopen_estimate")
    assert (moved["document_type"], moved["document_id"]) == ("sales_estimate", est["id"])
    assert moved["detail"] == {"number": EST, "invoice": inv["id"], "invoice_number": first}
    (cancelled,) = _audit(eng, "cancel_invoice")
    assert moved["actor"] == cancelled["actor"]
    assert moved["at"] <= cancelled["at"]  # the time of the move: the quote goes back, then the cancel's own row
    if not IS_SQLITE_RUN:  # written by the cancel's own transaction (file books have no xmin)
        with eng.connect() as conn:
            xmins = conn.execute(text("SELECT id, xmin::text FROM audit_log WHERE id IN (:a, :b)"),
                                 {"a": moved["id"], "b": cancelled["id"]}).all()
        assert len(xmins) == 2 and len({x for _, x in xmins}) == 1, xmins


# 6. get_estimate of an ordered quote names its invoice; after the cancel it reads open

def test_get_estimate_names_the_invoice_of_an_ordered_quote_and_reads_open_after_the_cancel(books, monkeypatch):
    eng, owner = books
    _quote(eng, owner, monkeypatch)
    out = door.act(eng, "get_estimate", {"estimate": EST}, owner)
    assert (out["data"]["status"], out["data"]["invoice"]) == ("open", None)
    first = _convert(eng, owner, monkeypatch)

    out = door.act(eng, "get_estimate", {"estimate": EST}, owner)
    assert out["kind"] == "read", out
    assert (out["data"]["status"], out["data"]["invoice"]) == ("ordered", first)
    assert "status ordered" in out["text"] and f"Converted to invoice {first}." in out["text"], out["text"]

    _cancel(eng, owner, monkeypatch, first)
    out = door.act(eng, "get_estimate", {"estimate": EST}, owner)
    assert (out["data"]["status"], out["data"]["invoice"]) == ("open", None)
    assert "status open" in out["text"] and first not in out["text"], out["text"]


# 7. the choices of an unknown or ambiguous quote number are at most 10

def test_an_unknown_quote_lists_the_ten_newest(books, monkeypatch):
    eng, owner = books
    numbers = []
    for day in range(1, 13):  # 12 quotes, one a day, so the newest are the last ones
        numbers.append(_play(eng, owner, "create_estimate",
                             {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
                             f"2026-11-{day:02d}", monkeypatch)["data"]["number"])
    refused = door.act(eng, "get_estimate", {"estimate": "EST-2026-99999"}, owner)
    assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "estimate_unknown", "estimate")
    newest = list(reversed(numbers))[:10]
    assert [c["label"] for c in refused["choices"]] == newest, refused
    assert refused["choices"][0] == {"label": numbers[-1], "fields": {"estimate": numbers[-1]}}
    refused = door.act(eng, "convert_estimate", {"estimate": "EST-2026-99999"}, owner)
    assert [c["label"] for c in refused["choices"]] == newest, refused


def test_an_ambiguous_tail_lists_the_matching_quotes_newest_first(books, monkeypatch):
    eng, owner = books
    with eng.begin() as conn:  # a quote of last year with the same tail as this year's first
        ctx = company_ctx(conn)
        conn.execute(q.estimate.insert().values(
            id="old-quote", company_id=ctx.company_id, number="EST-2025-00001",
            customer_id=conn.execute(select(m.party.c.id).where(m.party.c.name == "Bright Dental")).scalar_one(),
            posting_date=date(2025, 6, 1), valid_till=date(2025, 7, 1), currency="USD", total=Decimal("10.00"),
            status="open", created_at=datetime(2025, 6, 1, tzinfo=timezone.utc)))
    _quote(eng, owner, monkeypatch)
    _quote(eng, owner, monkeypatch, customer="Hooli")
    refused = door.act(eng, "get_estimate", {"estimate": "1"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "estimate_ambiguous"), refused
    assert [c["label"] for c in refused["choices"]] == [EST, "EST-2025-00001"], refused


# 8. the record of each conversion (sales_estimate_conversion, sq_0002): the reference the books rely on

def _conversions(eng):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(q.conversion).order_by(
            q.conversion.c.converted_at.nulls_first(), q.conversion.c.invoice_id)).mappings()]


def test_each_conversion_is_recorded_and_the_record_outlives_the_cancel(books, monkeypatch):
    eng, owner = books
    _quote(eng, owner, monkeypatch)
    assert _conversions(eng) == []
    first = _convert(eng, owner, monkeypatch)
    est, inv1 = _estimate(eng), _invoice(eng, first)
    (row,) = _conversions(eng)
    assert (row["company_id"], row["estimate_id"], row["invoice_id"]) == (est["company_id"], est["id"], inv1["id"])
    assert row["converted_at"] is not None
    if not IS_SQLITE_RUN:  # written by the conversion's own transaction (file books have no xmin)
        with eng.connect() as conn:
            xmins = conn.execute(text("SELECT (SELECT xmin::text FROM sales_estimate_conversion WHERE id = :c), "
                                      "(SELECT xmin::text FROM sales_invoice WHERE id = :i)"),
                                 {"c": row["id"], "i": inv1["id"]}).one()
        assert xmins[0] == xmins[1], xmins

    _cancel(eng, owner, monkeypatch, first)  # the quote goes back open, its link cleared: the record stays
    assert (_estimate(eng)["status"], _estimate(eng)["converted_invoice_id"]) == ("open", None)
    assert _conversions(eng) == [row]
    assert len(_audit(eng, "reopen_estimate")) == 1

    second = _convert(eng, owner, monkeypatch)  # a second conversion adds a second row
    inv2 = _invoice(eng, second)
    rows = _conversions(eng)
    assert len(rows) == 2 and rows[0] == row
    assert (rows[1]["estimate_id"], rows[1]["invoice_id"]) == (est["id"], inv2["id"])
    assert rows[1]["converted_at"] >= row["converted_at"]
    with eng.connect() as conn:  # the cancelled invoice still names its quote, by the record alone
        ctx = company_ctx(conn)
        assert call_service(ctx, "sales", "sales_quotes.invoice_estimate",
                            {"invoice_id": inv1["id"], "invoice_number": first}) == {"number": EST, "ordered": False}


@pytest.mark.postgres_only("database triggers")
def test_the_conversion_record_is_append_only(books, monkeypatch):
    eng, owner = books
    _quote(eng, owner, monkeypatch)
    two = _quote(eng, owner, monkeypatch, customer="Hooli")
    first = _convert(eng, owner, monkeypatch)
    before = _conversions(eng)
    assert len(before) == 1
    for sql, refused in (
            ("UPDATE sales_estimate_conversion SET invoice_id = 'another'", "UPDATE refused"),
            ("UPDATE sales_estimate_conversion SET converted_at = NULL", "UPDATE refused"),
            ("DELETE FROM sales_estimate_conversion", "DELETE refused"),
            ("TRUNCATE sales_estimate_conversion", "TRUNCATE refused")):
        with pytest.raises(DBAPIError) as caught:
            with eng.begin() as conn:
                conn.execute(text(sql))
        assert f"sales_estimate_conversion: {refused}" in str(caught.value.orig), (sql, caught.value)
    # no record of a conversion that did not happen: an open quote, or an ordered quote with another invoice
    inv = _invoice(eng, first)
    for n, (estimate_id, invoice_id) in enumerate(((_estimate(eng, two)["id"], inv["id"]),
                                                   (_estimate(eng)["id"], "another"))):
        with pytest.raises(DBAPIError) as caught:
            with eng.begin() as conn:
                conn.execute(q.conversion.insert().values(
                    id=f"forged-{n}", company_id=inv["company_id"], estimate_id=estimate_id,
                    invoice_id=invoice_id, converted_at=datetime(2026, 11, 20, tzinfo=timezone.utc)))
        assert "sales_estimate_conversion: a conversion is recorded only" in str(caught.value.orig), caught.value
    assert _conversions(eng) == before


@pytest.mark.postgres_only("migration history")
def test_the_migration_records_the_quotes_already_ordered_from_their_link(books, monkeypatch):
    """Books at sq_0001 with an ordered quote and an open one: sq_0002 records the ordered quote's conversion
    from its link (no time: converted before the record began), and the cancel then gives it back."""
    eng, owner = books
    _quote(eng, owner, monkeypatch)
    two = _quote(eng, owner, monkeypatch, customer="Hooli")
    first = _convert(eng, owner, monkeypatch)
    inv1, est = _invoice(eng, first), _estimate(eng)
    with eng.begin() as conn:  # back to sq_0001: no record table (sq_0002 replaces the quote rule again)
        conn.exec_driver_sql("DROP TABLE sales_estimate_conversion")
        conn.exec_driver_sql("DROP FUNCTION erpclaw_sales_estimate_conversion_insert()")
        conn.exec_driver_sql("ALTER TABLE sales_estimate_line DROP COLUMN listed")  # sq_0004 adds it again
        conn.exec_driver_sql("UPDATE alembic_version SET version_num = 'sq_0001' WHERE version_num = 'sq_0004'")
    with eng.begin() as conn:
        assert "sq_0001" in applied_revisions(conn) and "sq_0002" not in applied_revisions(conn)
        upgrade(conn, "sales_quotes@head")
    with eng.connect() as conn:
        assert "sq_0004" in applied_revisions(conn)  # the head: the stamp holds it alone
    (row,) = _conversions(eng)
    assert (row["company_id"], row["estimate_id"], row["invoice_id"], row["converted_at"]) == (
        est["company_id"], est["id"], inv1["id"], None)
    assert _estimate(eng, two)["status"] == "open"

    _cancel(eng, owner, monkeypatch, first)
    assert (_estimate(eng)["status"], _estimate(eng)["converted_invoice_id"]) == ("open", None)
    second = _convert(eng, owner, monkeypatch)
    rows = _conversions(eng)
    assert rows[0] == row and [r["invoice_id"] for r in rows] == [inv1["id"], _invoice(eng, second)["id"]]
    contract = REGISTRY.contracts["convert_estimate"]
    with eng.connect() as conn:
        back = contract.find_by_operation_key(company_ctx(conn), inv1["operation_key"])
    assert back is not None and back.text.startswith(f"Converted quote {EST} to invoice {first} ")
