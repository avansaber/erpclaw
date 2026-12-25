"""The cash view: profit and loss on a cash basis as one view of the whole ledger.

Each case plays its documents through the door, each on its own day, and asks the cash profit of a few periods.
The figures were worked out by hand. Day 1 is 1 Oct 2026, day 32 is 1 Nov 2026. A credit note on a paid invoice
with no money back yet is made the way the books allow it: the payment is undone after the periods asked, and the
credit note is entered with its own earlier day. A refund that stands on an invoice comes with a credit note, or
from a payment through the sales service. In every answer the change of money is the profit and every amount left
out, to the cent.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from sqlalchemy import select

import service_plugins as sp
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, plugins, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_reports.builders import profit_and_loss as pl

CUSTOMER = "Acme Corporation"
TODAY = "2027-01-20"
OCT, NOV, BOTH = (1, 31), (32, 61), (1, 61)
CLEARING = "1195"


def _day(n: int) -> str:
    return (dt.date(2026, 10, 1) + dt.timedelta(days=n - 1)).isoformat()


class Play:
    """One set of books, played through the door, one card on each day."""

    def __init__(self, eng, owner, monkeypatch):
        self.eng, self.owner, self.monkeypatch = eng, owner, monkeypatch

    def act(self, action: str, fields: dict, day: int | str | None = None) -> dict:
        when = _day(day) if isinstance(day, int) else (day or TODAY)
        self.monkeypatch.setenv("ERPCLAW_TODAY", when)
        try:
            card = door.act(self.eng, action, fields, self.owner)
            assert card["kind"] == "card", card
            posted = door.approve(self.eng, card["card_id"], card["digest"], self.owner)
            assert posted["kind"] == "posted", posted
            return posted
        finally:
            self.monkeypatch.setenv("ERPCLAW_TODAY", TODAY)

    def sale(self, day: int, *lines: tuple) -> str:
        """lines: (item, rate, taxed) or (item, rate, taxed, quantity)."""
        items = [{"item": line[0], "quantity": line[3] if len(line) > 3 else "1", "rate": line[1],
                  **({"taxes": ["VAT"]} if line[2] else {})} for line in lines]
        return self.act("create_invoice", {"customer": CUSTOMER, "items": items}, day)["data"]["number"]

    def pay(self, day: int, amount: str, invoice: str | None = None, account: str | None = None) -> str:
        fields = {"customer": CUSTOMER, "amount": amount, "date": _day(day)}
        if invoice:
            fields["invoice"] = invoice
        if account:
            fields["account"] = account
        return self.act("record_payment", fields, day)["data"]["number"]

    def unpay(self, day: int, payment: str) -> None:
        self.act("reverse_payment", {"payment": payment, "date": _day(day)}, day)

    def credit(self, day: int, invoice: str, items: list[dict] | None = None, back: bool = False) -> dict:
        fields = {"invoice": invoice, "date": _day(day)}
        fields.update({"items": items} if items else {"everything": True})
        if back:
            fields["refund_from"] = "1100"
        return self.act("create_credit_note", fields, day)["data"]

    def uncredit(self, day: int, number: str) -> None:
        self.act("reverse_credit_note", {"credit_note": number, "date": _day(day)}, day)

    def credit_unpaid(self, day: int, invoice: str, payment: str, items: list[dict] | None = None,
                      bounce: int = 70) -> str:
        """A credit note on a paid invoice with no money back: the payment is undone on day `bounce`, after the
        periods asked, and the credit note is entered after it with its own day."""
        self.unpay(bounce, payment)
        return self.credit(day, invoice, items)["number"]

    def collect(self, day: int, amount: str, invoice: str, account: str) -> None:
        """A payment into a card clearing account, through the sales service."""
        with self.eng.connect() as conn:
            customer = conn.execute(select(m.party.c.id).where(m.party.c.name == CUSTOMER)).scalar_one()
        self.act("caller_collect", {"items": [{
            "customer_id": customer, "amount": amount, "currency": "USD", "date": _day(day),
            "account_id": self.account_id(account), "mode": "invoice", "invoice": invoice}]}, day)

    def repay(self, day: int, payment: str, amount: str, invoice: str | None = None) -> None:
        """Money given back from a payment, through the sales service: its money ahead first, then the invoice."""
        item = {"payment": payment, "amount": amount, "currency": "USD", "date": _day(day),
                "account_id": self.account_id("1100")}
        if invoice:
            item["invoice"] = invoice
        self.act("caller_repay", {"items": [item]}, day)

    def account_id(self, number: str) -> str:
        with self.eng.connect() as conn:
            return ledger.account_by_number(company_ctx(conn), number)["id"]

    def entry(self, day: int, debit: str, credit: str, amount: str) -> None:
        self.act("record_journal", {"date": _day(day), "lines": [
            {"account": debit, "debit": amount}, {"account": credit, "credit": amount}]}, day)

    def deposit(self, day: int, quantity: str, rate: str, amount: str) -> tuple[str, str]:
        quote = self.act("create_estimate", {"customer": CUSTOMER, "items": [
            {"item": "Service", "quantity": quantity, "rate": rate}]}, day)["data"]["number"]
        held = self.act("request_deposit", {"estimate": quote, "amount": amount, "account": "2160"}, day)["data"]
        return quote, held["number"]

    def final(self, day: int, quote: str) -> str:
        return self.act("convert_estimate", {"estimate": quote}, day)["data"]["number"]

    def report(self, period: tuple[int, int]) -> dict:
        res = door.act(self.eng, "get_report", {"report": "profit_and_loss", "basis": "cash", "period": {
            "kind": "from_to", "start": _day(period[0]), "end": _day(period[1])}}, self.owner)
        assert res["kind"] == "read", res
        data = res["data"]
        assert data["difference"] == "0.00", (period, res["text"])
        assert Decimal(data["money_change"]) == Decimal(data["profit"]) + sum(
            (Decimal(x["amount"]) for x in data["left_out"]), Decimal(0)), data
        return res

    def profits(self, *periods: tuple[int, int]) -> list[Decimal]:
        return [Decimal(self.report(period)["data"]["profit"]) for period in periods]


@pytest.fixture
def play(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        game = Play(eng, owner, monkeypatch)
        game.act("set_up_company", {
            "name": "Cash View Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, "2025-01-01")
        game.act("add_customer", {"name": CUSTOMER}, "2025-01-01")
        for name in ("Service", "Extra"):
            game.act("add_item", {"name": name, "price": "100.00", "unit": "each", "kind": "service"}, "2025-01-01")
        game.act("add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"}, "2025-01-01")
        game.act("add_account", {"name": "Customer Deposits", "parent": "2000", "number": "2160"}, "2025-01-01")
        game.act("add_account", {"name": "Card Fees", "parent": "6000", "number": "6400"}, "2025-01-01")
        with eng.begin() as conn:
            ctx = company_ctx(conn)
            conn.execute(m.account.insert().values(
                id="acct-clearing", company_id=ctx.company_id, number=CLEARING, name="Card Clearing",
                root_type="asset", account_type="provider_clearing", is_group=False,
                parent_id=ledger.account_by_number(ctx, "1000")["id"]))
        from tests.sales_services.sales_caller_plugin import caller_plugin

        sp.install(monkeypatch, eng, caller_plugin())
        yield game
    finally:
        drop_everything(eng)
        eng.dispose()


def _two_accounts(game: Play, day: int, lines: dict[str, str]) -> str:
    """An invoice whose lines post to the named income accounts, made by an app through the sales service."""
    from tests.make_invoice import maker_plugin

    sp.install(game.monkeypatch, game.eng, maker_plugin.maker(with_check=False))
    with game.eng.connect() as conn:
        ctx = company_ctx(conn)
        customer = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.name == CUSTOMER)).scalar_one()
    made = game.act(maker_plugin.CARD, {"invoices": [{"customer_id": customer, "posting_date": _day(day), "lines": [
        {"account_id": game.account_id(number), "amount": amount} for number, amount in lines.items()]}]}, day)
    (number,) = made["data"]["numbers"]
    return number


# ---------------------------------------------------------------- the known cases

def ahead_then_invoice(g):
    g.pay(5, "100.00")
    g.sale(33, ("Service", "100.00", False))
    return [((OCT, NOV, BOTH), ("100.00", "0.00", "100.00"))]


def given_back_and_paid_again_on_one_day(g):
    k = g.pay(5, "100.00")
    i = g.sale(33, ("Service", "100.00", False))
    g.repay(41, k, "100.00")
    g.pay(41, "100.00", i)
    return [((OCT, NOV, BOTH), ("100.00", "0.00", "100.00"))]


def ahead_given_back_then_bounced(g):
    k = g.pay(5, "100.00")
    g.repay(36, k, "40.00")
    yield [((OCT, NOV, BOTH), ("100.00", "-40.00", "60.00"))]
    g.unpay(38, k)
    yield [((OCT, NOV, BOTH), ("100.00", "-140.00", "-40.00"))]


def deposit_taken_by_final(g):
    quote, deposit = g.deposit(2, "1", "2000.00", "400.00")
    g.pay(6, "400.00", deposit)
    final = g.final(38, quote)
    yield [((OCT, NOV, BOTH), ("0.00", "400.00", "400.00"))]
    g.pay(40, "800.00", final)
    yield [((OCT, NOV, BOTH), ("0.00", "1200.00", "1200.00"))]


def credit_on_the_line_without_tax(g):
    i = g.sale(5, ("Service", "100.00", True), ("Extra", "100.00", False))
    g.credit(6, i, [{"item": "Extra", "quantity": "1"}])
    g.pay(20, "120.00", i)
    return [((OCT,), ("100.00",))]


def discount_with_tax(g):
    i = g.sale(5, ("Service", "200.00", True))
    g.act("apply_invoice_discount", {"invoice": i, "amount": "24.00", "date": _day(6)}, 6)
    g.pay(20, "216.00", i)
    return [((OCT,), ("176.00",))]


def two_lines_of_ten_dollars_five(g):
    g.act("add_account", {"name": "Service Income", "parent": "4000", "number": "4200"}, 1)
    i = _two_accounts(g, 5, {"4100": "10.05", "4200": "10.05"})
    g.pay(20, "10.05", i)
    return [((OCT,), ("10.05",))]


def credit_on_a_paid_invoice_back_then_undone(g):
    i = g.sale(5, ("Service", "50.00", True, "2"))
    g.pay(6, "120.00", i)
    one = [{"item": "Service", "quantity": "1"}]
    first = g.credit(35, i, one, back=True)  # 60.00 back on day 35 with a credit note
    g.uncredit(35, first["number"])  # that note undone the same day: the money stays given back
    kept = g.credit(33, i, one)["number"]  # the credit note of day 33, before the money went back
    yield [((OCT, (32, 34), (1, 34)), ("100.00", "0.00", "100.00"))]
    yield [((OCT, NOV, BOTH), ("100.00", "-50.00", "50.00"))]
    g.uncredit(38, kept)  # 60.00 is owed again
    yield [((OCT, NOV, BOTH), ("100.00", "-50.00", "50.00"))]


def card_payment_fee_payout(g):
    i = g.sale(5, ("Service", "100.00", False))
    g.collect(8, "100.00", i, CLEARING)
    g.entry(8, "6400", CLEARING, "3.00")
    g.entry(10, "1100", CLEARING, "97.00")
    return [((OCT,), ("97.00",))]


def all_credited_then_back_next_month(g):
    i = g.sale(3, ("Service", "1000.00", True))
    g.pay(5, "1200.00", i)
    first = g.credit(37, i, back=True)
    g.uncredit(37, first["number"])
    g.credit(20, i)
    return [(((1, 19), (20, 31), OCT, NOV, BOTH), ("1000.00", "0.00", "1000.00", "-1000.00", "0.00"))]


def two_credit_notes_tax_only_in_the_first(g):
    i = g.sale(3, ("Service", "50.00", True, "2"), ("Extra", "100.00", False))
    k = g.pay(5, "220.00", i)
    back = g.credit(35, i, [{"item": "Service", "quantity": "1"}], back=True)  # 60.00 goes back on day 35
    g.uncredit(35, back["number"])
    g.credit_unpaid(10, i, k, [{"item": "Service", "quantity": "2"}])
    g.credit(12, i, [{"item": "Extra", "quantity": "1"}])
    yield [(((1, 34),), ("200.00",))]
    yield [((OCT, NOV, BOTH), ("200.00", "-50.00", "150.00"))]


def part_back_then_bounced(g):
    i = g.sale(3, ("Service", "100.00", True))
    k = g.pay(5, "120.00", i)
    g.repay(8, k, "50.00", i)
    g.unpay(33, k)
    return [((OCT, NOV, BOTH), ("58.33", "-100.00", "-41.67"))]


def all_credited_and_back_then_bounced(g):
    i = g.sale(3, ("Service", "100.00", True))
    k = g.pay(5, "120.00", i)
    g.credit(12, i, back=True)
    g.unpay(33, k)
    return [((OCT, NOV, BOTH), ("0.00", "-100.00", "-100.00"))]


def paid_too_much_then_back(g):
    i = g.sale(3, ("Service", "90.00", False))
    k = g.pay(5, "110.00", i)
    g.repay(35, k, "100.00")
    return [((OCT, NOV, BOTH), ("110.00", "-100.00", "10.00"))]


def back_bounced_paid_again(g):
    i = g.sale(3, ("Service", "100.00", False))
    k = g.pay(5, "100.00", i)
    g.repay(8, k, "50.00", i)
    g.unpay(33, k)
    g.pay(40, "150.00", i)
    return [((OCT, NOV, BOTH), ("50.00", "50.00", "100.00"))]


def final_with_deposit_goods_back(g):
    quote, deposit = g.deposit(2, "4", "30.00", "50.00")
    g.pay(3, "50.00", deposit)
    final = g.final(6, quote)
    g.pay(8, "70.00", final)
    g.credit(12, final, [{"item": "Service", "quantity": "1"}], back=True)
    return [((OCT,), ("90.00",))]


def goods_and_money_back(g):
    i = g.sale(3, ("Service", "30.00", False, "3"))
    g.pay(5, "110.00", i)
    g.credit(33, i, [{"item": "Service", "quantity": "2"}], back=True)
    return [((OCT, NOV, BOTH), ("110.00", "-60.00", "50.00"))]


def rent_back_one_stays_then_bounced(g):
    i = g.sale(3, ("Service", "100.00", True), ("Extra", "1.00", False))
    k = g.pay(5, "121.00", i)
    g.credit(12, i, [{"item": "Service", "quantity": "1"}], back=True)
    g.unpay(33, k)
    return [((OCT, NOV, BOTH), ("1.00", "-101.00", "-100.00"))]


CASES = {
    "money ahead, an invoice later, nothing done": ahead_then_invoice,
    "given back and paid again on one day": given_back_and_paid_again_on_one_day,
    "money ahead, 40 given back, then the payment bounces": ahead_given_back_then_bounced,
    "deposit 400, final 2000, then half of the rest paid": deposit_taken_by_final,
    "credit note on the line without tax": credit_on_the_line_without_tax,
    "discount of 24 on 200 and 40 tax": discount_with_tax,
    "two lines of 10.05, 10.05 paid": two_lines_of_ten_dollars_five,
    "credit note of 60 on a paid invoice, the money back, the note undone": credit_on_a_paid_invoice_back_then_undone,
    "card payment, fee 3, payout 97": card_payment_fee_payout,
    "1,200 paid, all credited in October, money back in November": all_credited_then_back_next_month,
    "two credit notes, tax only in the first, then 60 back": two_credit_notes_tax_only_in_the_first,
    "120 paid, 50 back, the 120 bounces": part_back_then_bounced,
    "120 paid, all credited, all back, the 120 bounces": all_credited_and_back_then_bounced,
    "110 paid, 90 on the invoice; 100 back": paid_too_much_then_back,
    "100 paid, 50 back, bounced, 150 paid": back_bounced_paid_again,
    "final 120, deposit 50, 70 paid; goods and money of 30 back": final_with_deposit_goods_back,
    "110 paid, 90 on the invoice; goods and money of 60 back": goods_and_money_back,
    "rent of 120 back with its money, 1 stays; the 121 bounces": rent_back_one_stays_then_bounced,
}


@pytest.mark.parametrize("name", list(CASES))
def test_known_cases(play, name):
    found = CASES[name](play)
    for step in [found] if isinstance(found, list) else found:  # each step is asked before the next one acts
        for periods, right in step:
            assert play.profits(*periods) == [Decimal(x) for x in right], (name, periods)


def test_a_foreign_payment_with_a_gain_and_money_ahead(play, tmp_path):
    """100.00 euros at the invoice's rate (110.00) with an exchange gain of 10.00, and 55.00 ahead."""
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    play.monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    number = play.act("create_invoice", {"customer": CUSTOMER, "currency": "EUR", "rate": "1.10", "items": [
        {"item": "Service", "quantity": "1", "rate": "100.00"}]}, 5)["data"]["number"]
    play.act("record_payment", {"invoice": number, "amount": "100.00", "rate": "1.20", "date": _day(8)}, 8)
    play.pay(8, "55.00")
    october = play.report(OCT)
    assert october["data"]["profit"] == "175.00", october["text"]
    assert october["data"]["money_ahead"] == "55.00", october["text"]
    assert {r["number"]: r["amount"] for r in october["data"]["rows"]} == {
        "4000": "110.00", "4100": "110.00", "6000": "-10.00", "6810": "-10.00"}, october["data"]["rows"]


def _figures(game: Play) -> list[dict]:
    return [game.report(period)["data"] for period in (OCT, NOV, BOTH)]


def test_undo_gives_the_figures_back_and_acting_again_gives_the_same(play):
    """A payment, a refund, a credit note and a final invoice: each done, undone on its day, and done again."""
    invoice = play.sale(3, ("Service", "50.00", True, "2"))
    other = play.sale(4, ("Service", "50.00", True), ("Extra", "50.00", False))
    play.pay(7, "55.00", other)  # half of 110.00: a credit note of the line without tax moves the split
    quote, deposit = play.deposit(5, "1", "500.00", "100.00")
    play.pay(6, "100.00", deposit)
    steps = []

    def payment():
        return play.pay(40, "140.00", invoice)

    def refund():
        play.repay(41, paid, "20.00")
        return _newest(play, "sales_refund")

    def credit_note():
        return play.credit(42, other, [{"item": "Extra", "quantity": "1"}])["number"]

    def final():
        return play.final(43, quote)

    before = _figures(play)
    paid = payment()
    after = _figures(play)
    assert after != before
    play.unpay(40, paid)
    assert _figures(play) == before
    paid = payment()
    assert _figures(play) == after
    steps.append("payment")

    before = after
    number = refund()
    after = _figures(play)
    assert after != before
    play.act("reverse_refund", {"refund": number, "date": _day(41)}, 41)
    assert _figures(play) == before
    refund()
    assert _figures(play) == after
    steps.append("refund")

    before = after
    number = credit_note()
    after = _figures(play)
    assert after != before
    play.uncredit(42, number)
    assert _figures(play) == before
    credit_note()
    assert _figures(play) == after
    steps.append("credit note")

    before = after
    number = final()
    after = _figures(play)
    assert after != before  # the final takes the deposit: 100.00 is income on its day
    play.act("cancel_invoice", {"invoice": number, "date": _day(43)}, 43)
    assert _figures(play) == before
    final()
    assert _figures(play) == after
    steps.append("final invoice")
    assert steps == ["payment", "refund", "credit note", "final invoice"]


def _newest(game: Play, voucher_type: str) -> str:
    """The number of the newest document of a type, from the books' own number lookup."""
    with game.eng.connect() as conn:
        refund = conn.execute(select(m.posting.c.voucher_id).where(
            m.posting.c.voucher_type == voucher_type).order_by(m.posting.c.seq.desc()).limit(1)).scalar_one()
        from erpclaw_sales import tables as t

        return conn.execute(select(t.refund.c.number).where(t.refund.c.id == refund)).scalar_one()


def _vat_account(game: Play) -> dict:
    with game.eng.connect() as conn:
        row = conn.execute(select(m.account.c.number, m.account.c.name).where(
            m.account.c.name.like("%VAT%"), m.account.c.is_group.is_(False))).one()
    return {"number": row.number, "name": row.name}


def _on(year: int, month: int, day: int) -> int:
    return (dt.date(year, month, day) - dt.date(2026, 10, 1)).days + 1


def test_a_credit_note_on_a_paid_invoice_changes_no_profit_until_the_money_goes_back(play):
    """1,000.00 and 200.00 tax paid on 10 Dec, credited in full on 20 Dec, given back on 5 Jan."""
    dec1, dec10, dec15, dec20, dec31 = (_on(2026, 12, d) for d in (1, 10, 15, 20, 31))
    jan1, jan5, jan20 = (_on(2027, 1, d) for d in (1, 5, 20))
    invoice = play.sale(dec1, ("Service", "1000.00", True))
    play.pay(dec10, "1200.00", invoice)
    play.act("open_fiscal_year", {"year": 2027})
    first = play.credit(jan5, invoice, back=True)  # the money goes back with a credit note of 5 Jan ...
    play.uncredit(jan5, first["number"])  # ... that is undone, so the money stays given back ...
    play.credit(dec20, invoice)  # ... and the credit note of 20 Dec stands
    to_15 = play.report((dec1, dec15))
    assert Decimal(to_15["data"]["profit"]) == Decimal("1000.00"), to_15["text"]
    december = play.report((dec1, dec31))
    assert Decimal(december["data"]["profit"]) == Decimal("1000.00"), december["text"]
    assert december["data"]["money_ahead"] == "1000.00"
    assert december["data"]["income_total"] == "1000.00"  # the money ahead is income on no account yet
    assert december["data"]["earlier_books"] == {"answer": None, "answered_on": None, "old_invoices": "0.00",
                                                "old_bills": "0.00"}  # no old item, no answer
    assert december["data"]["left_out"] == [{**_vat_account(play), "amount": "200.00"}]
    lines = december["text"].split("\n")
    assert "  Money paid ahead, on no invoice yet  1,000.00" in lines, december["text"]
    assert pl.AHEAD_TAX_WORDS in lines
    assert f"1,000.00 of it belongs to credit notes and was not given back yet. {pl.NOTES_WORDS}" in lines
    january = play.report((jan1, jan20))
    assert Decimal(january["data"]["profit"]) == Decimal("-1000.00"), january["text"]
    assert january["data"]["left_out"] == [{**_vat_account(play), "amount": "-200.00"}]
    assert Decimal(play.report((dec1, jan20))["data"]["profit"]) == 0


def test_the_tax_words_under_money_ahead_follow_the_books_not_the_period(play):
    """A lone payment ahead, in a period with no invoice: the words say tax may be inside it while the books
    charge sales tax, and not once the tax app is off."""
    play.pay(5, "100.00")
    october = play.report(OCT)
    lines = october["text"].split("\n")
    assert "  Money paid ahead, on no invoice yet  100.00" in lines, october["text"]
    assert pl.AHEAD_TAX_WORDS in lines, october["text"]
    with play.eng.begin() as conn:
        plugins.disable_plugin(conn, "tax")
    october = play.report(OCT)
    lines = october["text"].split("\n")
    assert "  Money paid ahead, on no invoice yet  100.00" in lines, october["text"]
    assert pl.AHEAD_TAX_WORDS not in lines, october["text"]


def test_the_words_under_the_accounts_name_every_figure():
    """Made-up figures: money ahead with sales tax on, a part of it from credit notes, eleven amounts left out
    (eight named, the rest in one sum), the change of money and a difference that is not explained."""
    from erpclaw_core.contracts import Shown
    from erpclaw_reports.cash_basis import CashView, LeftOut

    left = [LeftOut("2500", "Loan", Decimal("-5000.00")), LeftOut("2160", "Customer deposits", Decimal("1850.00")),
            LeftOut("2200", "Sales tax", Decimal("310.40")), LeftOut(None, "Old invoices", Decimal("300.00")),
            *[LeftOut(f"17{n}0", f"Asset {n}", Decimal("100.00")) for n in range(4)],
            *[LeftOut(f"18{n}0", f"Other {n}", Decimal("40.00")) for n in range(3)]]
    view = CashView({}, Decimal("1925.00"), Decimal("1000.00"), left, Decimal("68212.83"), Decimal("0.05"),
                    False, True)
    sh = Shown("USD")
    lines: list[str] = []
    figures = pl._cash_lines(view, sh, lines)
    assert lines == [
        "  Money paid ahead, on no invoice yet  1,925.00",
        "Sales tax inside it is not known before an invoice takes it.",
        f"1,000.00 of it belongs to credit notes and was not given back yet. {pl.NOTES_WORDS}",
        "Not in this profit: 2500 Loan -5,000.00; 2160 Customer deposits 1,850.00; 2200 Sales tax 310.40; "
        "Old invoices 300.00; 1700 Asset 0 100.00; 1710 Asset 1 100.00; 1720 Asset 2 100.00; "
        "1730 Asset 3 100.00; and 3 more, 120.00 in all.",
        "Money in bank, cash, card and clearing accounts changed by 68,212.83.",
        "0.05 of the change is not explained. Report this.",
    ]
    assert len(figures) == 13
    amounts = [(a.what, a.of, a.value) for a in sh.amounts]
    assert ("row", "Money paid ahead, on no invoice yet", "1925.00") in amounts
    assert ("row", "2500 Loan", "-5000.00") in amounts and ("row", "Old invoices", "300.00") in amounts
    assert ("row", "left out, the rest", "120.00") in amounts
    assert ("row", "change of money", "68212.83") in amounts and ("row", "not explained", "0.05") in amounts
    quiet = CashView({}, Decimal("0"), Decimal("0"), [], Decimal("10.00"), Decimal("0"), False, False)
    lines = []
    pl._cash_lines(quiet, Shown("USD"), lines)
    assert lines == ["Money in bank, cash, card and clearing accounts changed by 10.00."]
