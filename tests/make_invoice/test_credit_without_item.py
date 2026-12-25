"""A credit note takes back a line that has no item (postage, a fee) by amount, to the account it was posted to,
with its tax; goods keep going back by quantity. Made-up books: Hooli buys two mugs at 10.00 and pays 5.00 postage
to 4300 Postage Income, with and without VAT 10% on top."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_sales import service as sales_service
from erpclaw_sales import stock_sales as ss
from erpclaw_sales import tables as t

from make_books import Books, books, play  # books: the fixture

D = Decimal


@pytest.fixture
def shop(books: Books, monkeypatch):
    books.customer("Hooli", "payables@hooli.example")
    books.warehouse("Main Warehouse", default=True)
    books.stock_item("Mug", "10.00", "Main Warehouse")
    books.receive("Mug", "Main Warehouse", "20", "4.00", date(2026, 10, 1))
    books.income_account("4300", "Postage Income")
    books.opening_account()
    play(books.engine, books.owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "10"}, None, monkeypatch)
    books.plant(monkeypatch)
    return books


def _sell(shop: Books, taxes: list[str] | None = None, postage: str = "5.00") -> str:
    """Two mugs at 10.00 and one line of postage to 4300, each with the taxes named."""
    extra = {"taxes": taxes} if taxes else {}
    _, out = shop.make([{"customer_id": shop.ids["Hooli"], "lines": [
        {"item_id": shop.ids["Mug"], "quantity": "2", **extra},
        {"account_id": shop.ids["4300 Postage Income"], "amount": postage, "note": "Shipping", **extra}]}])
    assert out.status == "committed", out.text
    return out.data["numbers"][0]


def _credit(shop: Books, number: str, **what):
    return play(shop.engine, shop.owner, "create_credit_note", {"invoice": number, **what}, None, shop.monkeypatch)


def _refused(shop: Books, number: str, **what) -> dict:
    out = door.act(shop.engine, "create_credit_note", {"invoice": number, **what}, shop.owner)
    assert out["kind"] == "refusal", out
    return out


def _books(shop: Books) -> dict[str, Decimal]:
    """Debit less credit of every account that the books touched, by account number, nothing when it is zero."""
    le, a = m.ledger_entry, m.account
    out: dict[str, Decimal] = {}
    with shop.engine.connect() as conn:
        for number, debit, credit in conn.execute(select(a.c.number, le.c.debit, le.c.credit).join(
                a, a.c.id == le.c.account_id).where(le.c.company_id == shop.company)):
            out[number] = out.get(number, D("0.00")) + debit - credit
    return {number: v for number, v in out.items() if v != 0}


def _income_and_tax(shop: Books) -> dict[str, Decimal]:
    """The sales, returns, postage and tax accounts: what is left of the sale after every credit."""
    books = _books(shop)
    out = {"4100": books.get("4100", D("0.00")) + books.get("4130", D("0.00")),  # sales net of the returns account
           "4300": books.get("4300", D("0.00")), "2210": books.get("2210", D("0.00"))}
    return {n: v for n, v in out.items() if v != 0}


def _note_lines(shop: Books, number: str) -> list[dict]:
    with shop.engine.connect() as conn:
        note = conn.execute(select(t.credit_note.c.id).where(
            t.credit_note.c.company_id == shop.company, t.credit_note.c.number == number)).scalar_one()
        return [dict(r) for r in conn.execute(select(t.credit_note_line).where(
            t.credit_note_line.c.credit_note_id == note).order_by(t.credit_note_line.c.line_no)).mappings()]


def _state(shop: Books, number: str) -> tuple[Decimal, str]:
    inv = shop.invoice(number)
    return inv["outstanding"], inv["status"]


# 3. goods only, all, a share twice: each account and the tax are zero at the end

def test_goods_only_leaves_the_postage(shop: Books):
    number = _sell(shop)
    assert _state(shop, number) == (D("25.00"), "submitted")
    _, posted = _credit(shop, number, items=[{"item": "Mug", "quantity": "2"}])
    assert posted["data"] == {"number": "CN-2026-00001", "total": "20.00"}
    assert _state(shop, number) == (D("5.00"), "submitted")
    assert _income_and_tax(shop) == {"4300": D("-5.00")}
    assert [(r["item_id"] is None, r["account_id"], r["note"]) for r in _note_lines(shop, "CN-2026-00001")] == [
        (False, None, None)]


def test_everything_takes_the_postage_back_to_its_own_account(shop: Books):
    number = _sell(shop)
    card = approvals.propose(shop.engine, REGISTRY.contracts["create_credit_note"],
                             {"invoice": number, "everything": True}, company_id=shop.company)
    assert card.status == "card", card.text
    values = [value for label, value in card.card["lines"] if label == "Credit"]
    assert "Shipping 5.00, back to 4300 Postage Income." in values, values
    assert any((a["label"], a["value"]) == ("Credit", "5.00") for a in card.card["amounts"]), card.card["amounts"]
    assert approvals.approve(shop.engine, card.approval_id, card.digest).status == "committed"
    assert _state(shop, number) == (D("0.00"), "credited")
    assert _income_and_tax(shop) == {}
    assert "1200" not in _books(shop)
    note = shop.invoice(number)
    line = _note_lines(shop, "CN-2026-00001")[1]
    assert (line["item_id"], line["quantity"], line["rate"], line["amount"], line["note"]) == (
        None, D("1"), D("5.00"), D("5.00"), "Shipping")
    assert line["account_id"] == shop.ids["4300 Postage Income"] and note["status"] == "credited"


def test_a_share_twice_with_tax_ends_at_zero_in_every_account(shop: Books):
    number = _sell(shop, taxes=["VAT"])  # 20.00 + 5.00 + 2.50 tax
    assert _state(shop, number) == (D("27.50"), "submitted")
    _, first = _credit(shop, number, items=[{"text": "Shipping", "amount": "3.75"}])
    assert first["data"]["total"] == "4.13"  # 3.75 and 0.375 of tax, the half cent up
    assert _income_and_tax(shop)["4300"] == D("-1.25") and _income_and_tax(shop)["2210"] == D("-2.12")
    _, second = _credit(shop, number, items=[{"line": 2, "amount": "1.25"}])
    assert second["data"]["total"] == "1.37"  # the last share takes the last cent of the postage tax: 0.12
    assert _income_and_tax(shop) == {"4100": D("-20.00"), "2210": D("-2.00")}
    no = _refused(shop, number, items=[{"text": "Shipping", "amount": "0.01"}])
    assert no["code"] == "over_credit", no
    _, goods = _credit(shop, number, items=[{"item": "Mug", "quantity": "2"}])
    assert goods["data"]["total"] == "22.00"
    assert _income_and_tax(shop) == {}
    assert _state(shop, number) == (D("0.00"), "credited")
    rest = [r["amount"] for r in _note_lines(shop, "CN-2026-00002")]
    assert rest == [D("1.25")]


def test_a_line_is_found_by_its_exact_text_or_asks(shop: Books):
    _, out = shop.make([{"customer_id": shop.ids["Hooli"], "lines": [
        {"account_id": shop.ids["4300 Postage Income"], "amount": "4.00", "note": "Shipping"},
        {"account_id": shop.ids["4300 Postage Income"], "amount": "6.00", "note": "Shipping"}]}])
    number = out.data["numbers"][0]
    no = _refused(shop, number, items=[{"text": "Shipping", "amount": "1.00"}])
    assert no["code"] == "invoice_line_ambiguous" and len(no["choices"]) == 2, no
    no = _refused(shop, number, items=[{"text": "shipping"}])
    assert no["code"] == "invoice_line_unknown", no
    _credit(shop, number, items=[{"line": 2}])  # no amount: all that is left of line 2
    assert _state(shop, number) == (D("4.00"), "submitted")


# 4. a final invoice with a discount and a deposit taken off: the discount is split over the goods only

def test_the_discount_of_a_final_invoice_is_split_over_the_goods_only(shop: Books):
    goods = [{"id": "a", "amount": D("60.00"), "deposit_invoice_id": None},
             {"id": "b", "amount": D("60.00"), "deposit_invoice_id": None},
             {"id": "c", "amount": D("-50.00"), "deposit_invoice_id": "dep"}]
    inv = {"discount_amount": D("12.00"), "currency": "USD"}
    with shop.engine.connect() as conn:
        nets = ss.discounted_nets(company_ctx(conn, company_id=shop.company), inv, list(enumerate(goods, 1)))
    assert nets == {"a": D("54.00"), "b": D("54.00"), "c": D("-50.00")}
    assert sum(nets.values(), D("0")) == D("58.00")  # the final invoice's total: 120.00 - 12.00 - 50.00
    assert nets["a"] + nets["b"] == D("108.00")  # all goods back give exactly goods less the discount


# 5. the undo of a credit note with postage, and then a credit again

def test_undo_a_credit_note_with_postage_then_credit_again(shop: Books):
    number = _sell(shop, taxes=["VAT"])
    _credit(shop, number, items=[{"text": "Shipping", "amount": "3.75"}, {"item": "Mug", "quantity": "1"}])
    before = _books(shop)
    play(shop.engine, shop.owner, "reverse_credit_note", {"credit_note": "CN-2026-00001"}, None, shop.monkeypatch)
    assert _state(shop, number) == (D("27.50"), "submitted")
    assert _income_and_tax(shop) == {"4100": D("-20.00"), "4300": D("-5.00"), "2210": D("-2.50")}
    _, again = _credit(shop, number, items=[{"text": "Shipping", "amount": "3.75"}, {"item": "Mug", "quantity": "1"}])
    assert again["data"]["number"] == "CN-2026-00002"
    assert _books(shop) == before
    _, rest = _credit(shop, number, everything=True)
    assert _state(shop, number) == (D("0.00"), "credited")
    assert _income_and_tax(shop) == {}


# the refusals that stay, with their true words

def test_a_line_that_is_not_income_stays_refused(shop: Books):
    shop.make([{"customer_id": shop.ids["Hooli"], "due_date": "2026-01-17", "lines": [{"amount": "1200.00"}],
                "opening": {"original_date": "2025-12-18", "old_number": "QB-101"}}])
    out = _refused(shop, "INV-2026-00001", everything=True)
    assert out["code"] == "credit_line_not_income", out
    assert out["text"].startswith("Line 1 of INV-2026-00001 is not income"), out["text"]
    assert out["text"].endswith("Give a discount or write the invoice off instead."), out["text"]


# 16. a line of 0.10 with two taxes inside, ten shares of 0.01

def test_two_taxes_inside_a_line_of_ten_cents_go_back_in_ten_shares(shop: Books, monkeypatch):
    for name in ("Duty A", "Duty B"):
        play(shop.engine, shop.owner, "add_tax_rate",
             {"name": name, "kind": "sale", "rate": "10", "price_included": True}, None, monkeypatch)
    _, out = shop.make([{"customer_id": shop.ids["Hooli"], "lines": [
        {"account_id": shop.ids["4300 Postage Income"], "amount": "0.10", "note": "Handling",
         "taxes": ["Duty A", "Duty B"]}]}])
    number = out.data["numbers"][0]
    assert _state(shop, number) == (D("0.10"), "submitted")
    for k in range(10):
        _, posted = _credit(shop, number, items=[{"text": "Handling", "amount": "0.01"}])
        assert posted["data"]["total"] == "0.01", (k, posted)
    assert _state(shop, number) == (D("0.00"), "credited")
    leftover = _books(shop)
    assert not any(leftover.get(n) for n in ("1200", "4300", "2210")), leftover


# the card's books rows name the account that each leg posts to

def _posted_note(shop: Books, number: str) -> dict[str, Decimal]:
    """Debit less credit of each account number in the entry of the note."""
    le, a = m.ledger_entry, m.account
    out: dict[str, Decimal] = {}
    with shop.engine.connect() as conn:
        cn = conn.execute(select(t.credit_note.c.id).where(
            t.credit_note.c.company_id == shop.company, t.credit_note.c.number == number)).scalar_one()
        for name, debit, credit in conn.execute(select(a.c.name, le.c.debit, le.c.credit).join(
                a, a.c.id == le.c.account_id).join(m.posting, m.posting.c.id == le.c.posting_id).where(
                le.c.company_id == shop.company, m.posting.c.voucher_id == cn)):
            out[name] = out.get(name, D("0.00")) + debit - credit
    return out


def _books_rows(card) -> list[str]:
    return list(card.card["books"])


def test_the_card_of_a_taxed_share_names_the_postage_account(shop: Books):
    number = _sell(shop, taxes=["VAT"])
    card = approvals.propose(shop.engine, REGISTRY.contracts["create_credit_note"],
                             {"invoice": number, "items": [{"text": "Shipping", "amount": "3.75"}]},
                             company_id=shop.company)
    assert card.status == "card", card.text
    rows = _books_rows(card)
    assert "Postage Income +3.75" in rows and not any(r.startswith("Sales ") for r in rows), rows
    assert "VAT +0.38" in rows and "Accounts Receivable (Hooli) -4.13" in rows, rows
    assert approvals.approve(shop.engine, card.approval_id, card.digest).status == "committed"
    posted = _posted_note(shop, "CN-2026-00001")
    assert posted["Postage Income"] == D("3.75"), posted


def test_the_card_of_everything_names_each_account_it_posts_to(shop: Books):
    number = _sell(shop)
    card = approvals.propose(shop.engine, REGISTRY.contracts["create_credit_note"],
                             {"invoice": number, "everything": True}, company_id=shop.company)
    assert card.status == "card", card.text
    rows = _books_rows(card)
    returns = [r for r in rows if r.endswith("+20.00")]
    assert len(returns) == 1 and not returns[0].startswith("Postage Income"), rows
    assert "Postage Income +5.00" in rows, rows
    assert approvals.approve(shop.engine, card.approval_id, card.digest).status == "committed"
    posted = _posted_note(shop, "CN-2026-00001")
    assert posted["Postage Income"] == D("5.00"), posted
    assert posted[returns[0].rsplit(" +", 1)[0]] == D("20.00"), posted


def _left(shop: Books, number: str) -> dict[str, tuple[Decimal, Decimal]]:
    """Given back and left of each income line of the invoice's posting, by account number."""
    le, a = m.ledger_entry, m.account
    inv = shop.invoice(number)
    with shop.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=shop.company)
        posting = conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == "sales_invoice", m.posting.c.voucher_id == inv["id"])).scalar_one()
        rows = conn.execute(select(le.c.line_no, a.c.number).join(a, a.c.id == le.c.account_id).where(
            le.c.posting_id == posting, a.c.root_type == "income")).all()
        out = {}
        for line_no, account in rows:
            got = sales_service.income_left(ctx, sales_service.IncomeLeftIn(posting_id=posting, line=line_no))
            out[account] = (D(got["given_back"]), D(got["left"]))
    return out


def test_income_left_follows_each_income_line_by_its_account(shop: Books):
    number = _sell(shop)
    assert _left(shop, number) == {"4100": (D("0.00"), D("20.00")), "4300": (D("0.00"), D("5.00"))}
    _credit(shop, number, items=[{"text": "Shipping", "amount": "3.75"}])
    assert _left(shop, number) == {"4100": (D("0.00"), D("20.00")), "4300": (D("3.75"), D("1.25"))}
    play(shop.engine, shop.owner, "reverse_credit_note", {"credit_note": "CN-2026-00001"}, None, shop.monkeypatch)
    _credit(shop, number, items=[{"item": "Mug", "quantity": "1"}])
    assert _left(shop, number) == {"4100": (D("10.00"), D("10.00")), "4300": (D("0.00"), D("5.00"))}
    play(shop.engine, shop.owner, "reverse_credit_note", {"credit_note": "CN-2026-00002"}, None, shop.monkeypatch)
    assert _left(shop, number) == {"4100": (D("0.00"), D("20.00")), "4300": (D("0.00"), D("5.00"))}
    _credit(shop, number, everything=True)
    assert _left(shop, number) == {"4100": (D("20.00"), D("0.00")), "4300": (D("5.00"), D("0.00"))}
