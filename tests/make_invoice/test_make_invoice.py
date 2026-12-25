"""Normal and opening invoices made for another plugin, through the planted maker's card."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import call_service
from erpclaw_sales import tables as t
from tests.support.books import changed, picture

from make_books import Books, books, play  # books: the fixture


@pytest.fixture
def ready(books: Books, monkeypatch):
    books.customer("Acme Corporation", "billing@acme.example")
    books.customer("Hooli", "payables@hooli.example")
    books.item("Fitting Service", "90.00")
    books.income_account("4200", "Consulting")
    books.opening_account()
    books.plant(monkeypatch)
    return books


def test_normal_invoice_with_item_and_account_lines(ready: Books):
    card, out = ready.make([{
        "customer_id": ready.ids["Acme Corporation"],
        "lines": [{"item_id": ready.ids["Fitting Service"], "quantity": "2"},
                  {"account_id": ready.ids["4200 Consulting"], "amount": "50.00", "note": "Setup fee"}]}])
    assert out.status == "committed", out.text
    assert out.data["numbers"] == ["INV-2026-00001"]
    inv = ready.invoice("INV-2026-00001")
    assert inv["status"] == "submitted" and inv["total"] == Decimal("230.00")
    assert inv["posting_date"] == date(2026, 10, 26) and inv["due_date"] == date(2026, 11, 25)
    assert inv["opening"] is False and inv["made_by"] == "invoice_maker"
    assert inv["original_date"] is None and inv["old_number"] is None
    assert ready.posting("sales_invoice", inv["id"]) == [
        ("1200", "Acme Corporation", Decimal("230.00"), Decimal("0.00")),
        ("4100", None, Decimal("0.00"), Decimal("180.00")),
        ("4200", None, Decimal("0.00"), Decimal("50.00"))]
    with ready.engine.connect() as conn:
        lines = conn.execute(select(t.invoice_line).where(
            t.invoice_line.c.company_id == ready.company,
            t.invoice_line.c.invoice_id == inv["id"]).order_by(t.invoice_line.c.line_no)).mappings().all()
        assert [dict(r) for r in lines][0]["item_id"] == ready.ids["Fitting Service"]
        stored = [dict(r) for r in lines][1]
        assert stored["item_id"] is None and stored["account_id"] == ready.ids["4200 Consulting"]
        assert stored["quantity"] == Decimal("1") and stored["rate"] == Decimal("50.00")
        assert stored["amount"] == Decimal("50.00") and stored["item_kind"] is None
        assert stored["note"] == "Setup fee"
        audit = conn.execute(select(m.audit_log).where(
            m.audit_log.c.company_id == ready.company, m.audit_log.c.action == "make_invoice",
            m.audit_log.c.document_id == inv["id"])).mappings().one()
        assert "invoice_maker" in str(audit["detail"])
    with ready.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=ready.company)
        state = call_service(ctx, "invoice_maker", "sales.invoice_state", {"invoice_id": inv["id"]})
    assert state == {"number": "INV-2026-00001", "status": "submitted", "total": "230.00",
                     "outstanding": "230.00", "opening": False, "made_by": "invoice_maker",
                     "paid": "0.00", "given_back": "0.00", "credited": "0.00", "discounted": "0.00",
                     "written_off": "0.00", "payments": [], "refunds": [], "credit_notes": [], "discounts": [], "write_offs": []}


def test_given_rate_and_sent_dates(ready: Books):
    _, out = ready.make([{
        "customer_id": ready.ids["Hooli"], "posting_date": "2026-09-15", "due_date": "2026-10-15",
        "lines": [{"item_id": ready.ids["Fitting Service"], "quantity": "1", "rate": "100.00"}]}])
    assert out.status == "committed", out.text
    inv = ready.invoice("INV-2026-00001")
    assert inv["total"] == Decimal("100.00")
    assert inv["posting_date"] == date(2026, 9, 15) and inv["due_date"] == date(2026, 10, 15)


def test_stock_item_issues_at_its_cost(ready: Books):
    ready.warehouse("Main Warehouse", default=True)
    ready.stock_item("Copper Wire", "28.00", "Main Warehouse")
    ready.receive("Copper Wire", "Main Warehouse", "10", "18.00", date(2026, 10, 1))
    card = ready.preview([{
        "customer_id": ready.ids["Acme Corporation"],
        "lines": [{"item_id": ready.ids["Copper Wire"], "quantity": "2"}]}])
    _, out = ready.make([{
        "customer_id": ready.ids["Acme Corporation"],
        "lines": [{"item_id": ready.ids["Copper Wire"], "quantity": "2"}]}])
    assert out.status == "committed", out.text
    inv = ready.invoice("INV-2026-00001")
    assert inv["total"] == Decimal("56.00")
    assert ready.posting("sales_invoice", inv["id"]) == [
        ("1200", "Acme Corporation", Decimal("56.00"), Decimal("0.00")),
        ("1300", None, Decimal("0.00"), Decimal("36.00")),
        ("4100", None, Decimal("0.00"), Decimal("56.00")),
        ("5100", None, Decimal("36.00"), Decimal("0.00"))]
    with ready.engine.connect() as conn:
        issues = conn.execute(select(t.invoice_issue).where(
            t.invoice_issue.c.company_id == ready.company)).mappings().all()
        assert len(issues) == 1 and issues[0]["cost"] == Decimal("36.00")


def test_short_stock_reaches_the_caller(ready: Books):
    ready.warehouse("Main Warehouse", default=True)
    ready.stock_item("Copper Wire", "28.00", "Main Warehouse")
    ready.receive("Copper Wire", "Main Warehouse", "1", "18.00", date(2026, 10, 1))
    with pytest.raises(Refusal) as exc:
        ready.make([{"customer_id": ready.ids["Acme Corporation"],
                     "lines": [{"item_id": ready.ids["Copper Wire"], "quantity": "2"}]}])
    assert exc.value.code == "insufficient_stock"


def test_opening_invoices_post_on_the_start(ready: Books):
    _, out = ready.make([
        {"customer_id": ready.ids["Acme Corporation"], "due_date": "2026-01-17",
         "lines": [{"amount": "1200.00"}],
         "opening": {"original_date": "2025-12-18", "old_number": "QB-101"}},
        {"customer_id": ready.ids["Hooli"], "due_date": "2025-12-20",
         "lines": [{"amount": "450.00", "note": "December balance"}],
         "opening": {"original_date": "2025-11-20", "old_number": "QB-102"}},
        {"customer_id": ready.ids["Acme Corporation"], "due_date": "2026-01-27",
         "lines": [{"amount": "800.50"}],
         "opening": {"original_date": "2025-12-28", "old_number": "QB-103"}}])
    assert out.status == "committed", out.text
    assert out.data["numbers"] == ["INV-2026-00001", "INV-2026-00002", "INV-2026-00003"]
    first = ready.invoice("INV-2026-00001")
    assert first["posting_date"] == date(2026, 1, 1) and first["due_date"] == date(2026, 1, 17)
    assert first["opening"] is True and first["made_by"] == "invoice_maker"
    assert first["original_date"] == date(2025, 12, 18) and first["old_number"] == "QB-101"
    assert first["total"] == Decimal("1200.00") and first["outstanding"] == Decimal("1200.00")
    second = ready.invoice("INV-2026-00002")
    assert second["posting_date"] == date(2026, 1, 1) and second["due_date"] == date(2025, 12, 20)
    assert ready.posting("sales_invoice", first["id"]) == [
        ("1200", "Acme Corporation", Decimal("1200.00"), Decimal("0.00")),
        ("1910", None, Decimal("0.00"), Decimal("1200.00"))]
    assert ready.posting("sales_invoice", second["id"]) == [
        ("1200", "Hooli", Decimal("450.00"), Decimal("0.00")),
        ("1910", None, Decimal("0.00"), Decimal("450.00"))]
    with ready.engine.connect() as conn:
        notes = conn.execute(select(t.invoice_line.c.note).join(
            t.invoice, (t.invoice.c.company_id == t.invoice_line.c.company_id)
            & (t.invoice.c.id == t.invoice_line.c.invoice_id)).where(
            t.invoice_line.c.company_id == ready.company).order_by(t.invoice.c.number)).scalars().all()
    assert notes == ["Opening balance, QB-101 of 18 Dec 2025", "December balance",
                     "Opening balance, QB-103 of 28 Dec 2025"]


def test_opening_due_date_defaults_to_original_plus_thirty(ready: Books):
    _, out = ready.make([{
        "customer_id": ready.ids["Hooli"], "lines": [{"amount": "10.00"}],
        "opening": {"original_date": "2025-12-01", "old_number": "QB-1"}}])
    assert out.status == "committed", out.text
    assert ready.invoice("INV-2026-00001")["due_date"] == date(2025, 12, 31)


def test_preview_writes_nothing_but_its_approval(ready: Books):
    invoice = {"customer_id": ready.ids["Acme Corporation"],
               "lines": [{"item_id": ready.ids["Fitting Service"], "quantity": "1"},
                         {"account_id": ready.ids["4200 Consulting"], "amount": "5.00"}]}
    before = picture(ready.engine)
    card = ready.preview([invoice])
    assert card.status == "card", (card.status, card.text)
    assert set(changed(before, picture(ready.engine))) == {"approval"}


def test_locked_start_refuses_and_stores_nothing(ready: Books):
    play(ready.engine, ready.owner, "lock_periods", {"through": "2026-01-31"}, None, ready.monkeypatch)
    invoice = {"customer_id": ready.ids["Acme Corporation"], "lines": [{"amount": "1200.00"}],
               "opening": {"original_date": "2025-12-18", "old_number": "QB-101"}}
    with pytest.raises(Refusal) as exc:
        ready.preview([invoice])
    assert exc.value.code == "period_closed"
    with pytest.raises(Refusal) as exc:
        ready.make([invoice])
    assert exc.value.code == "period_closed"
    with ready.engine.connect() as conn:
        assert conn.execute(select(t.invoice.c.id).where(
            t.invoice.c.company_id == ready.company)).all() == []


def test_unknown_customer_item_and_account(ready: Books):
    with pytest.raises(Refusal) as exc:
        ready.make([{"customer_id": "00000000-0000-0000-0000-000000000000",
                     "lines": [{"amount": "1.00", "account_id": ready.ids["4200 Consulting"]}]}])
    assert exc.value.code == "customer_unknown"
    with pytest.raises(Refusal) as exc:
        ready.make([{"customer_id": ready.ids["Acme Corporation"],
                     "lines": [{"item_id": "00000000-0000-0000-0000-000000000000", "quantity": "1"}]}])
    assert exc.value.code == "item_unknown"
    with pytest.raises(Refusal) as exc:
        ready.make([{"customer_id": ready.ids["Acme Corporation"],
                     "lines": [{"account_id": "00000000-0000-0000-0000-000000000000", "amount": "1.00"}]}])
    assert exc.value.code == "account_unknown"
    with ready.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=ready.company)
        with pytest.raises(Refusal) as exc:
            call_service(ctx, "invoice_maker", "sales.invoice_state",
                         {"invoice_id": "00000000-0000-0000-0000-000000000000"})
    assert exc.value.code == "invoice_unknown"


def _normal(ready: Books, lines, **over):
    return {"customer_id": ready.ids["Acme Corporation"], "lines": lines, **over}


def test_line_kind_and_bad_figures(ready: Books):
    item, account = ready.ids["Fitting Service"], ready.ids["4200 Consulting"]
    both = _normal(ready, [{"item_id": item, "account_id": account, "quantity": "1", "amount": "1.00"}])
    with pytest.raises(Refusal) as exc:
        ready.make([both])
    assert exc.value.code == "line_kind"
    neither = _normal(ready, [{"quantity": "1"}])
    with pytest.raises(Refusal) as exc:
        ready.make([neither])
    assert exc.value.code == "line_kind"
    zero_qty = _normal(ready, [{"item_id": item, "quantity": "0"}])
    with pytest.raises(Refusal) as exc:
        ready.make([zero_qty])
    assert exc.value.code == "bad_quantity"
    missing_qty = _normal(ready, [{"item_id": item}])
    with pytest.raises(Refusal) as exc:
        ready.make([missing_qty])
    assert exc.value.code == "bad_quantity"
    zero_amount = _normal(ready, [{"account_id": account, "amount": "0.00"}])
    with pytest.raises(Refusal) as exc:
        ready.make([zero_amount])
    assert exc.value.code == "bad_amount"


def test_account_must_be_a_live_income_leaf(ready: Books):
    for number in ("1200", "4000", "1100"):
        with pytest.raises(Refusal) as exc:
            ready.make([_normal(ready, [{"account_id": ready.account_id(number), "amount": "1.00"}])])
        assert exc.value.code == "account_not_income", number
        assert exc.value.message.endswith("is not a usable income account.")
    with ready.engine.begin() as conn:
        conn.execute(update(m.account).where(
            m.account.c.company_id == ready.company, m.account.c.number == "4200").values(frozen=True))
    with pytest.raises(Refusal) as exc:
        ready.make([_normal(ready, [{"account_id": ready.ids["4200 Consulting"], "amount": "1.00"}])])
    assert exc.value.code == "account_not_income"


def test_date_rules(ready: Books):
    item = ready.ids["Fitting Service"]
    future = _normal(ready, [{"item_id": item, "quantity": "1"}], posting_date="2026-10-27")
    with pytest.raises(Refusal) as exc:
        ready.make([future])
    assert exc.value.code == "future_date"
    early_due = _normal(ready, [{"item_id": item, "quantity": "1"}], due_date="2026-10-25")
    with pytest.raises(Refusal) as exc:
        ready.make([early_due])
    assert exc.value.code == "due_before_invoice"
    late_original = {"customer_id": ready.ids["Acme Corporation"], "lines": [{"amount": "1.00"}],
                     "opening": {"original_date": "2026-10-27", "old_number": "QB-1"}}
    with pytest.raises(Refusal) as exc:
        ready.make([late_original])
    assert exc.value.code == "future_date"


def test_opening_shape_and_unique_old_number(ready: Books):
    item = ready.ids["Fitting Service"]
    dated = {"customer_id": ready.ids["Acme Corporation"], "posting_date": "2026-01-01",
             "lines": [{"amount": "1.00"}],
             "opening": {"original_date": "2025-12-18", "old_number": "QB-1"}}
    with pytest.raises(Refusal) as exc:
        ready.make([dated])
    assert exc.value.code == "opening_fields"
    assert exc.value.message.startswith("An opening invoice names no item, no account and no date;")
    with_item = {"customer_id": ready.ids["Acme Corporation"],
                 "lines": [{"item_id": item, "quantity": "1"}],
                 "opening": {"original_date": "2025-12-18", "old_number": "QB-1"}}
    with pytest.raises(Refusal) as exc:
        ready.make([with_item])
    assert exc.value.code == "opening_fields"
    _, out = ready.make([{"customer_id": ready.ids["Acme Corporation"], "lines": [{"amount": "1.00"}],
                          "opening": {"original_date": "2025-12-18", "old_number": "QB-1"}}])
    assert out.status == "committed", out.text
    twice = {"customer_id": ready.ids["Hooli"], "lines": [{"amount": "2.00"}],
             "opening": {"original_date": "2025-12-18", "old_number": "QB-1"}}
    with pytest.raises(Refusal) as exc:
        ready.make([twice])
    assert exc.value.code == "opening_number_taken"
    assert exc.value.message == "QB-1 is already an opening invoice (INV-2026-00001)."


def test_opening_needs_its_clearing_account(books: Books, monkeypatch):
    from sqlalchemy import delete

    books.customer("Acme Corporation")
    books.plant(monkeypatch)
    with books.engine.begin() as conn:
        conn.execute(delete(m.account).where(
            m.account.c.company_id == books.company, m.account.c.number == "1910"))
    with pytest.raises(Refusal) as exc:
        books.make([{"customer_id": books.ids["Acme Corporation"], "lines": [{"amount": "1.00"}],
                      "opening": {"original_date": "2025-12-18", "old_number": "QB-1"}}])
    assert exc.value.code == "no_opening_clearing_account"


def test_input_shapes_are_refused_at_the_boundary(ready: Books):
    item = ready.ids["Fitting Service"]
    long_note = _normal(ready, [{"account_id": ready.ids["4200 Consulting"], "amount": "1.00",
                                 "note": "x" * 501}])
    with pytest.raises(Refusal) as exc:
        ready.make([long_note])
    assert exc.value.code == "service_input"
    many = _normal(ready, [{"item_id": item, "quantity": "1"}] * 21)
    with pytest.raises(Refusal) as exc:
        ready.make([many])
    assert exc.value.code == "service_input"
    long_old = {"customer_id": ready.ids["Acme Corporation"], "lines": [{"amount": "1.00"}],
                "opening": {"original_date": "2025-12-18", "old_number": "Q" * 41}}
    with pytest.raises(Refusal) as exc:
        ready.make([long_old])
    assert exc.value.code == "service_input"


def test_write_needs_a_declaring_card(ready: Books):
    invoice = _normal(ready, [{"item_id": ready.ids["Fitting Service"], "quantity": "1"}])
    with ready.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=ready.company)
        with pytest.raises(Refusal) as exc:
            call_service(ctx, "invoice_maker", "sales.make_invoice", invoice)
    assert exc.value.code == "service_outside_commit"
    with ready.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=ready.company)
        with pytest.raises(Refusal) as exc:
            call_service(ctx, "reports", "sales.make_invoice", invoice)
    assert exc.value.code == "undeclared_service"


def test_tagged_lines_store_and_post_their_tags(ready: Books):
    play(ready.engine, ready.owner, "add_dimension_kind", {"name": "Department"}, None, ready.monkeypatch)
    play(ready.engine, ready.owner, "add_dimension_value",
         {"kind": "Department", "name": "North"}, None, ready.monkeypatch)
    play(ready.engine, ready.owner, "add_dimension_value",
         {"kind": "Department", "name": "South"}, None, ready.monkeypatch)
    card = ready.preview([_normal(
        ready, [{"item_id": ready.ids["Fitting Service"], "quantity": "1",
                 "dimensions": {"Department": "North"}},
                {"account_id": ready.ids["4200 Consulting"], "amount": "10.00",
                 "dimensions": {"Department": "South"}}])])
    assert card.status == "card", (card.status, card.text)
    _, out = ready.make([_normal(
        ready, [{"item_id": ready.ids["Fitting Service"], "quantity": "1",
                 "dimensions": {"Department": "North"}},
                {"account_id": ready.ids["4200 Consulting"], "amount": "10.00",
                 "dimensions": {"Department": "South"}}])])
    assert out.status == "committed", out.text
    inv = ready.invoice("INV-2026-00001")
    with ready.engine.connect() as conn:
        sets = conn.execute(select(t.invoice_line.c.dimension_set_id).where(
            t.invoice_line.c.company_id == ready.company,
            t.invoice_line.c.invoice_id == inv["id"]).order_by(t.invoice_line.c.line_no)).scalars().all()
        assert len(set(sets)) == 2 and None not in sets
        tagged = conn.execute(select(m.ledger_entry.c.dimension_set_id).where(
            m.ledger_entry.c.company_id == ready.company).join(
            m.posting, m.posting.c.id == m.ledger_entry.c.posting_id).where(
            m.posting.c.voucher_type == "sales_invoice",
            m.posting.c.voucher_id == inv["id"])).scalars().all()
        assert sorted(s for s in tagged if s is not None) == sorted(sets)
    with pytest.raises(Refusal) as exc:
        ready.make([_normal(ready, [{"item_id": ready.ids["Fitting Service"], "quantity": "1",
                                     "dimensions": {"Region": "North"}}])])
    assert exc.value.code == "dimension_kind_unknown"
    assert exc.value.data.get("field") == "lines.1.dimensions"
    with pytest.raises(Refusal) as exc:
        ready.make([_normal(ready, [{"item_id": ready.ids["Fitting Service"], "quantity": "1",
                                     "dimensions": {"Department": "East"}}])])
    assert exc.value.code == "dimension_value_unknown"
    with pytest.raises(Refusal) as exc:
        ready.make([_normal(ready, [{"item_id": ready.ids["Fitting Service"], "quantity": "1",
                                     "dimensions": {f"K{i}": "v" for i in range(6)}}])])
    assert exc.value.code == "too_many_dimensions"
    with ready.engine.begin() as conn:
        conn.execute(update(m.dimension_value).where(
            m.dimension_value.c.company_id == ready.company,
            m.dimension_value.c.name == "North").values(frozen=True))
    with pytest.raises(Refusal) as exc:
        ready.make([_normal(ready, [{"item_id": ready.ids["Fitting Service"], "quantity": "1",
                                     "dimensions": {"Department": "North"}}])])
    assert exc.value.code == "dimension_value_frozen"
