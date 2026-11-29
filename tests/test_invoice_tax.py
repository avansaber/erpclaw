"""Invoices and credit notes show tax, through the door on fresh made-up books."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from erpclaw_core import approvals, db, door, setup
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY, disable_plugin
from erpclaw_sales import NO_TAX_NOTICE
from erpclaw_sales import tables as t

TODAY = "2026-11-15"
CUSTOMER = "Bright Dental"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Invoice Tax Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        for action, fields in (("add_customer", {"name": CUSTOMER}),
                               ("add_item", {"name": "Cleaning", "price": "90.00"})):
            card = door.act(eng, action, fields, owner)
            assert card["kind"] == "card", card
            assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _tax_lines(card):
    return [row["value"] for row in card["rows"] if row["label"] == "Tax"]


def _add_tax(eng, owner, name, kind="sale", rate="20", **kw):
    fields = {"name": name, "kind": kind, "rate": rate, **kw}
    card = door.act(eng, "add_tax_rate", fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == number)).mappings().one())


def _stored(eng, voucher_type, voucher_id):
    from erpclaw_core.db import metadata

    line = metadata.tables["tax_line"]
    link = metadata.tables["tax_line_tax"]
    with eng.connect() as conn:
        rows = [dict(r) for r in conn.execute(select(line).where(
            line.c.voucher_type == voucher_type,
            line.c.voucher_id == voucher_id).order_by(line.c.kind)).mappings()]
        links = [dict(r) for r in conn.execute(select(link)).mappings()]
    return rows, links


def test_invoice_with_vat_posts_tax_to_its_liability_account(books):
    eng, owner = books
    added = _add_tax(eng, owner, "VAT")
    assert added["data"]["account"] == "2210"
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Cleaning", "quantity": "3", "taxes": ["VAT"]}]}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Item"]["value"] == "3 x Cleaning @ 90.00 = 270.00 plus VAT 54.00"
    assert rows["Item"]["amounts"] == ["90.00", "270.00", "54.00"]
    assert _tax_lines(card) == ["VAT on 270.00 = 54.00"]
    assert rows["Untaxed"]["value"] == "270.00 USD"
    assert rows["Total"]["value"] == "324.00 USD"
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        ("Accounts Receivable (Bright Dental) +324.00", "324.00"),
        ("Sales +270.00", "270.00"),
        ("VAT +54.00", "54.00")]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "INV-2026-00001", "total": "324.00"}
    assert posted["ledger"][0]["lines"] == [
        {"account": "1200", "name": "Accounts Receivable", "side": "debit",
         "amount": "324.00", "party": CUSTOMER},
        {"account": "4100", "name": "Sales", "side": "credit",
         "amount": "270.00", "party": None},
        {"account": "2210", "name": "Tax payable \u2014 VAT", "side": "credit",
         "amount": "54.00", "party": None}]
    inv = _invoice(eng, "INV-2026-00001")
    assert inv["status"] == "submitted" and inv["outstanding"] == Decimal("324.00")
    stored, links = _stored(eng, "sales_invoice", inv["id"])
    assert [(r["kind"], r["base"], r["amount"], r["direction"]) for r in stored] == [
        ("base", Decimal("270.00"), Decimal("270.00"), "out"),
        ("tax", Decimal("270.00"), Decimal("54.00"), "out")]
    assert len(links) == 1 and links[0]["owner_type"] == "sales_invoice_line"


def test_draft_then_submit_posts_identical_lines_and_stores_once(books):
    eng, owner = books
    _add_tax(eng, owner, "VAT")
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Cleaning", "quantity": "3", "taxes": ["VAT"]}],
        "submit": False}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Item"]["value"] == "3 x Cleaning @ 90.00 = 270.00 plus VAT 54.00"
    assert _tax_lines(card) == ["VAT on 270.00 = 54.00"]
    assert len(card["books"]) == 1 and card["books"][0]["amount"] is None
    draft = door.approve(eng, card["card_id"], card["digest"], owner)
    assert draft["kind"] == "posted", draft
    assert draft["ledger"] == []
    inv_id = _invoice(eng, "INV-2026-00001")["id"]
    stored, _ = _stored(eng, "sales_invoice", inv_id)
    assert [(r["kind"], r["base"], r["amount"]) for r in stored] == [
        ("base", Decimal("270.00"), Decimal("270.00")),
        ("tax", Decimal("270.00"), Decimal("54.00"))]
    card = door.act(eng, "submit_invoice", {"invoice": "INV-2026-00001"}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Item"]["value"] == "3 x Cleaning @ 90.00 = 270.00 plus VAT 54.00"
    assert _tax_lines(card) == ["VAT on 270.00 = 54.00"]
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        ("Accounts Receivable (Bright Dental) +324.00", "324.00"),
        ("Sales +270.00", "270.00"),
        ("VAT +54.00", "54.00")]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"])
            for ln in posted["ledger"][0]["lines"]] == [
        ("1200", "debit", "324.00", CUSTOMER),
        ("4100", "credit", "270.00", None),
        ("2210", "credit", "54.00", None)]
    assert _invoice(eng, "INV-2026-00001")["status"] == "submitted"
    stored, links = _stored(eng, "sales_invoice", inv_id)
    assert len(stored) == 2 and len(links) == 1


def test_price_included_tax_comes_out_of_the_net(books):
    eng, owner = books
    _add_tax(eng, owner, "VAT6", rate="6", price_included=True)
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Cleaning", "quantity": "1", "rate": "106.00",
                   "taxes": ["VAT6"]}]}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Total"]["value"] == "106.00 USD"
    assert rows["Untaxed"]["value"] == "100.00 USD"
    assert _tax_lines(card) == ["VAT6 on 100.00 = 6.00"]
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        ("Accounts Receivable (Bright Dental) +106.00", "106.00"),
        ("Sales +100.00", "100.00"),
        ("VAT6 +6.00", "6.00")]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in posted["ledger"][0]["lines"]] == [
        ("1200", "debit", "106.00"),
        ("4100", "credit", "100.00"),
        ("2210", "credit", "6.00")]


def test_credit_note_mirrors_the_invoice_tax_with_negative_rows(books):
    eng, owner = books
    _add_tax(eng, owner, "VAT")
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Cleaning", "quantity": "3", "taxes": ["VAT"]}]}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(eng, "create_credit_note", {
        "invoice": "INV-2026-00001",
        "items": [{"item": "Cleaning", "quantity": "1"}]}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Credit"]["value"] == "line 1: 1 x Cleaning @ 90.00 = 90.00 plus VAT 18.00"
    assert rows["Untaxed"]["value"] == "90.00 USD"
    assert _tax_lines(card) == ["VAT on 90.00 = 18.00"]
    assert rows["Total credit"]["value"] == "108.00 USD"
    assert rows["Outstanding after"]["value"] == "216.00 USD"
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        ("Sales +90.00", "90.00"),
        ("VAT +18.00", "18.00"),
        ("Accounts Receivable (Bright Dental) -108.00", "108.00"),
        ("The invoice is credited, not paid: no payment or refund is recorded.", None)]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in posted["ledger"][0]["lines"]] == [
        ("4100", "debit", "90.00"),
        ("2210", "debit", "18.00"),
        ("1200", "credit", "108.00")]
    assert _invoice(eng, "INV-2026-00001")["outstanding"] == Decimal("216.00")
    with eng.connect() as conn:
        credit_id = conn.execute(select(t.credit_note.c.id).where(
            t.credit_note.c.number == posted["data"]["number"])).scalar_one()
    stored, links = _stored(eng, "sales_credit_note", credit_id)
    assert [(r["kind"], r["base"], r["amount"], r["direction"]) for r in stored] == [
        ("base", Decimal("-90.00"), Decimal("-90.00"), "out"),
        ("tax", Decimal("-90.00"), Decimal("-18.00"), "out")]
    assert [ln["owner_type"] for ln in links].count("sales_credit_note_line") == 1


def test_tax_refusals_write_nothing(books):
    eng, owner = books
    _add_tax(eng, owner, "VAT")
    _add_tax(eng, owner, "PTAX", kind="purchase")
    _add_tax(eng, owner, "OLD", start="2026-01-01", end="2026-01-31")
    cases = [
        (["NOPE"], "tax_unknown"),
        (["PTAX"], "tax_not_for_sale"),
        (["OLD"], "tax_expired"),
    ]
    for taxes, code in cases:
        before = snapshot(eng)
        out = door.act(eng, "create_invoice", {
            "customer": CUSTOMER,
            "items": [{"item": "Cleaning", "quantity": "3", "taxes": taxes}]}, owner)
        assert out["kind"] == "refusal" and out["code"] == code, out
        assert changes(before, snapshot(eng)) == {}
    out = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Cleaning", "quantity": "3",
                   "taxes": ["T1", "T2", "T3", "T4", "T5", "T6"]}]}, owner)
    assert out["kind"] == "refusal" and out["code"] == "invalid_field", out


def test_tax_plugin_off_keeps_notice_and_named_tax_is_planned(books):
    eng, owner = books
    with eng.begin() as conn:
        disable_plugin(conn, "tax")
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Cleaning", "quantity": "3"}]}, owner)
    assert card["kind"] == "card", card
    assert _tax_lines(card) == [NO_TAX_NOTICE]
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        ("Accounts Receivable (Bright Dental) +270.00", "270.00"),
        ("Sales +270.00", "270.00")]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert len(posted["ledger"][0]["lines"]) == 2
    before = snapshot(eng)
    out = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Cleaning", "quantity": "3", "taxes": ["VAT"]}]}, owner)
    assert out["kind"] == "nothing_fits", out
    assert changes(before, snapshot(eng)) == {}
    with pytest.raises(Refusal) as caught:
        approvals.propose(eng, REGISTRY.contracts["create_invoice"], {
            "customer": CUSTOMER,
            "items": [{"item": "Cleaning", "quantity": "3", "taxes": ["VAT"]}]})
    assert caught.value.code == "planned" and caught.value.capability == "planned.tax"
    assert caught.value.message == "Tax on invoices is not switched on in these books."


def test_deactivating_a_tax_on_a_draft_is_refused_until_submitted(books):
    eng, owner = books
    _add_tax(eng, owner, "VAT")
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Cleaning", "quantity": "3", "taxes": ["VAT"]}],
        "submit": False}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    before = snapshot(eng)
    out = door.act(eng, "change_tax_rate", {"tax": "VAT", "active": False}, owner)
    assert out["kind"] == "refusal" and out["code"] == "tax_in_use", out
    assert changes(before, snapshot(eng)) == {}
    card = door.act(eng, "submit_invoice", {"invoice": "INV-2026-00001"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(eng, "change_tax_rate", {"tax": "VAT", "active": False}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"


def test_untaxed_invoice_with_tax_on_shows_no_tax_row(books):
    eng, owner = books
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Cleaning", "quantity": "3"}]}, owner)
    assert card["kind"] == "card", card
    assert _tax_lines(card) == ["No tax on any line."]
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        ("Accounts Receivable (Bright Dental) +270.00", "270.00"),
        ("Sales +270.00", "270.00")]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in posted["ledger"][0]["lines"]] == [
        ("1200", "debit", "270.00"), ("4100", "credit", "270.00")]


def test_fixed_discount_splits_across_lines_before_tax(books):
    eng, owner = books
    _add_tax(eng, owner, "VAT")
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER, "discount_amount": "36.00",
        "items": [{"item": "Cleaning", "quantity": "3", "taxes": ["VAT"]},
                  {"item": "Cleaning", "quantity": "1", "taxes": ["VAT"]}]}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Net"]["value"] == "360.00 USD"
    assert rows["Discount"]["value"] == "36.00 USD"
    assert rows["Untaxed"]["value"] == "324.00 USD"
    assert _tax_lines(card) == ["VAT on 324.00 = 64.80"]
    assert rows["Total"]["value"] == "388.80 USD"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in posted["ledger"][0]["lines"]] == [
        ("1200", "debit", "388.80"),
        ("4100", "credit", "324.00"),
        ("2210", "credit", "64.80")]


def test_partial_credits_add_to_the_invoice_line_tax(books):
    eng, owner = books
    _add_tax(eng, owner, "VAT")
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Cleaning", "quantity": "3", "taxes": ["VAT"]}]}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    totals = []
    for _ in range(3):
        card = door.act(eng, "create_credit_note", {
            "invoice": "INV-2026-00001",
            "items": [{"item": "Cleaning", "quantity": "1"}]}, owner)
        assert card["kind"] == "card", card
        totals.append(_rows(card)["Total credit"]["value"])
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert totals == ["108.00 USD"] * 3
    inv = _invoice(eng, "INV-2026-00001")
    assert inv["outstanding"] == Decimal("0.00") and inv["status"] == "credited"


def test_no_tax_flag_ignores_named_taxes(books):
    eng, owner = books
    _add_tax(eng, owner, "VAT")
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER, "no_tax": True,
        "items": [{"item": "Cleaning", "quantity": "3", "taxes": ["VAT"]}]}, owner)
    assert card["kind"] == "card", card
    assert "ignored" in _tax_lines(card)[0]
    assert _rows(card)["Total"]["value"] == "270.00 USD"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in posted["ledger"][0]["lines"]] == [
        ("1200", "debit", "270.00"), ("4100", "credit", "270.00")]


def test_exempt_customer_invoice_carries_no_tax(books):
    eng, owner = books
    _add_tax(eng, owner, "VAT")
    card = door.act(eng, "set_customer_tax_exempt",
                    {"customer": CUSTOMER, "exempt": True}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Cleaning", "quantity": "3", "taxes": ["VAT"]}]}, owner)
    assert card["kind"] == "card", card
    assert _tax_lines(card) == ["No tax on any line."]
    assert _rows(card)["Total"]["value"] == "270.00 USD"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert len(posted["ledger"][0]["lines"]) == 2
    inv_id = _invoice(eng, posted["data"]["number"])["id"]
    stored, _ = _stored(eng, "sales_invoice", inv_id)
    assert stored == []


def test_creation_discount_taxes_the_discounted_base(books):
    eng, owner = books
    _add_tax(eng, owner, "VAT")
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER, "discount_percent": 10,
        "items": [{"item": "Cleaning", "quantity": "3", "taxes": ["VAT"]}]}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Net"]["value"] == "270.00 USD"
    assert rows["Discount"]["value"] == "27.00 USD (10%)"
    assert rows["Item"]["value"] == "3 x Cleaning @ 90.00 = 270.00 plus VAT 48.60"
    assert rows["Total"]["value"] == "291.60 USD"
    assert rows["Untaxed"]["value"] == "243.00 USD"
    assert _tax_lines(card) == ["VAT on 243.00 = 48.60"]
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        ("Accounts Receivable (Bright Dental) +291.60", "291.60"),
        ("Sales +243.00", "243.00"),
        ("VAT +48.60", "48.60")]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["ledger"][0]["lines"] == [
        {"account": "1200", "name": "Accounts Receivable", "side": "debit",
         "amount": "291.60", "party": CUSTOMER},
        {"account": "4100", "name": "Sales", "side": "credit",
         "amount": "243.00", "party": None},
        {"account": "2210", "name": "Tax payable \u2014 VAT", "side": "credit",
         "amount": "48.60", "party": None}]
