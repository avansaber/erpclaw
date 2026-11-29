"""The year-end gates, the checklist and the close card read the books' own figures.

The engine's `ledger.close_year` sums the functional columns and posts its closing lines at those amounts. The
gates the checklist and the close card show must sum the same columns, so the card the owner approves is the
posting the books get (rule 1): a foreign line counts at its books amount, never at its transaction amount.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from erpclaw_core import door, ledger
from erpclaw_core.common import new_id, now
from erpclaw_core.masters import create_party

from year_end_books import books, close_direct, ctx_of, freeze_account, lock, owner, post  # noqa: F401


def foreign(books, posting_date: date, debit: str, credit: str, amount: str, currency: str, rate: str):
    """A balanced foreign posting through the ledger, as setup: both lines in `currency` at `rate`."""
    with books.begin() as conn:
        ctx = ctx_of(conn)
        acc = {n: ledger.account_by_number(ctx, n)["id"] for n in {debit, credit}}
        amt, r = Decimal(amount), Decimal(rate)
        return ledger.post(ctx, posting_date, "journal", new_id(), [
            ledger.Line(acc[debit], debit=amt, currency=currency, rate=r),
            ledger.Line(acc[credit], credit=amt, currency=currency, rate=r)])


def ready_with_foreign_sale(books):
    """2025 closed; in 2026 a sale of 800.00 EUR at 1.085 (868.00 USD in the books) and 100.00 USD rent;
    every 2026 period locked."""
    foreign(books, date(2026, 3, 10), "1100", "4100", "800.00", "EUR", "1.085")
    post(books, date(2026, 6, 5), "6100", "1100", "100.00")
    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    lock(books, date(2026, 12, 31))


def test_close_card_shows_what_the_close_posts(books, owner):
    ready_with_foreign_sale(books)
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["4100 Sales"] == "Credit 868.00"
    assert rows["6100 Rent"] == "Debit 100.00"
    assert rows["Net"] == "Profit 768.00 to 3100 Retained Earnings"
    assert [(book["text"], book["amount"]) for book in card["books"]] == [
        ("4100 Sales: debit 868.00", "868.00"), ("6100 Rent: credit 100.00", "100.00"),
        ("3100 Retained Earnings: credit 768.00", "768.00")]

    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"year": 2026, "net": "768.00"}
    lines = [(line["account"], line["side"], line["amount"]) for line in posted["ledger"][0]["lines"]]
    assert lines == [("4100", "debit", "868.00"), ("6100", "credit", "100.00"), ("3100", "credit", "768.00")]
    # The card's books lines are exactly the posted lines.
    assert [book["amount"] for book in card["books"]] == [amount for _, _, amount in lines]


def test_checklist_states_the_books_net(books, owner):
    ready_with_foreign_sale(books)
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["ready"] is True
    assert read["data"]["items"][8]["figure"] == "profit 768.00 to 3100"
    assert "4100 Sales: credit 868.00." in read["text"]
    assert "Net profit 768.00 to 3100 Retained Earnings." in read["text"]
    assert read["amounts"] == [
        {"what": "row", "of": "4100", "value": "868.00", "currency": "USD"},
        {"what": "row", "of": "6100", "value": "100.00", "currency": "USD"},
        {"what": "value", "of": "net", "value": "768.00", "currency": "USD"}]


def test_frozen_gate_sees_a_books_balance_the_transaction_columns_hide(books, owner):
    """6100 holds a debit of 100.00 EUR at 1.085 (108.50) and a credit of 100.00 EUR at 1.09 (109.00): nothing
    in euros, a credit of 0.50 in the books. Frozen, it blocks the close; the preview says so, not the commit."""
    foreign(books, date(2026, 3, 10), "6100", "1100", "100.00", "EUR", "1.085")
    foreign(books, date(2026, 4, 10), "1100", "6100", "100.00", "EUR", "1.09")
    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    lock(books, date(2026, 12, 31))
    freeze_account(books, "6100")

    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["ready"] is False
    assert read["data"]["items"][8] == {"name": "balances", "pass": False,
                                        "figure": "6100 Rent frozen with balance 0.50"}

    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert (card["kind"], card.get("code")) == ("refusal", "frozen_account"), card
    assert card["text"] == "6100 Rent is frozen and has a balance; the year cannot close past it."


def test_drafts_figure_adds_books_amounts(books, owner):
    """A draft of 100.00 EUR (108.50 in the books) and a draft of 90.00 USD: 198.50, not 190.00."""
    from erpclaw_sales.tables import invoice

    foreign(books, date(2026, 3, 10), "1100", "4100", "800.00", "EUR", "1.085")
    with books.begin() as conn:
        ctx = ctx_of(conn)
        customer = create_party(ctx, "customer", "Draft Customer")
        for number, currency, total, rate, functional in (
                ("INV-2026-0041", "EUR", "100.00", "1.085", "108.50"),
                ("INV-2026-0042", "USD", "90.00", None, "90.00")):
            conn.execute(invoice.insert().values(
                id=new_id(), company_id=ctx.company_id, number=number, customer_id=customer,
                posting_date=date(2026, 12, 20), due_date=date(2027, 1, 19), currency=currency,
                total=Decimal(total), outstanding=Decimal("0.00"),
                rate=Decimal(rate) if rate is not None else None, functional_currency=ctx.currency,
                functional_total=Decimal(functional), functional_outstanding=Decimal("0.00"),
                status="draft", created_at=now()))
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    drafts = read["data"]["items"][6]
    assert drafts == {"name": "drafts", "pass": False,
                      "figure": "2 draft documents dated in 2026: INV-2026-0041, INV-2026-0042, 198.50"}
