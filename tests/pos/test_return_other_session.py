"""A counter return goes into the session that is open now; the session of the sale keeps its figures."""
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select

from erpclaw_core.common import company_ctx
from tests.pos.scenarios import TILL, Counter

BACK = TILL | dict(name="Back", cash_account="1011", card_account="1016")
SIDE = TILL | dict(name="Side", cash_account="1012", card_account="1017")


def two_tills(engine, *, goods=False):
    """A sale at Front in session one, which is closed, and a second till Back with its own drawer account."""
    c = Counter(engine).start(with_goods=goods)
    for number, name in (("1011", "Back Drawer"), ("1016", "Back Card"), ("1012", "Side Drawer"), ("1017", "Side Card")):
        c.play("add_account", name=name, number=number, parent="1000")
        c.play("change_account", account=number, role="bank")
    c.play("set_up_till", **BACK)
    c.play("set_up_till", **SIDE)
    return c


def sold_and_closed(c, *, card="0", tendered="40.00"):
    sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="3", rate="10")], card_amount=card,
                            cash_tendered=tendered))["data"]
    first = c.session
    old_close = c.play("close_till_session", session=first, counted_cash=format(Decimal(sale["cash_due"]) + 100, "f"))
    return sale, first, old_close


def later_day(engine, sale):
    from erpclaw_pos import tables as pt

    with engine.begin() as conn:
        conn.execute(pt.sale.update().where(pt.sale.c.number == sale["number"])
                     .values(date=date.fromisoformat(sale["date"]) - timedelta(days=1)))


def session_row(c, number):
    return next(row for row in c.read("list_till_sessions")["sessions"] if row["number"] == number)


def derived(engine, number):
    """The figures of a session worked out from its rows, never the stored count."""
    from erpclaw_pos.contracts.session import by_number, totals

    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return totals(ctx, by_number(ctx, number))[0]


def test_return_on_a_later_day_from_another_till_leaves_the_old_close_alone(engine):
    c = two_tills(engine)
    sale, first, old_close = sold_and_closed(c, tendered="40.00")
    later_day(engine, sale)
    second = c.play("open_till_session", till="Back", float_counted="50.00")["number"]
    before = derived(engine, first)
    card = c.act("return_counter_sale", sale=sale["number"], tender="cash", items=[dict(item="Gift Wrap", quantity="1")])
    day = date.fromisoformat(sale["date"]) - timedelta(days=1)
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Session"] == f"Sale of {day.day} {day:%b}, session {first}. Money leaves session {second}."
    returned = c.approve(card)["data"]
    assert (returned["refund"], returned["payout"], returned["session"], returned["till"]) == (
        "10.80", "10.80", second, "Back")
    assert derived(engine, first) == before
    assert session_row(c, first)["cash_refunds"] == old_close["cash_refunds"] == "0.00"
    now = session_row(c, second)
    assert (now["cash_refunds"], now["expected"], now["sale_count"]) == ("10.80", "39.20", 0)
    new_close = c.play("close_till_session", session=second, counted_cash="39.20")
    assert (new_close["cash_refunds"], new_close["expected"], new_close["difference"]) == ("10.80", "39.20", "0.00")
    assert old_close["cash_refunds"] == "0.00"
    assert session_row(c, first)["expected"] == old_close["expected"]
    assert derived(engine, first) == before


def test_cash_return_leaves_the_drawer_that_is_open_now(engine):
    from erpclaw_core import models

    c = two_tills(engine)
    sale, first, _ = sold_and_closed(c)
    later_day(engine, sale)
    c.play("open_till_session", till="Back", float_counted="50.00")
    c.play("return_counter_sale", sale=sale["number"], tender="cash", everything=True)
    with engine.connect() as conn:
        rows = conn.execute(select(models.account.c.number, models.ledger_entry.c.debit,
                                   models.ledger_entry.c.credit).select_from(
            models.ledger_entry.join(models.account, models.account.c.id == models.ledger_entry.c.account_id))
            .where(models.account.c.number.in_(("1010", "1011")))).all()
    out = {number: sum(Decimal(r.credit) for r in rows if r.number == number) for number in ("1010", "1011")}
    assert out == {"1010": Decimal("0"), "1011": Decimal("32.40")}


def test_card_return_goes_back_on_the_card_account_of_the_sale_and_counts_in_the_open_session(engine):
    from erpclaw_core import models

    c = two_tills(engine)
    sale, first, old_close = sold_and_closed(c, card="20.00", tendered="12.40")
    later_day(engine, sale)
    second = c.play("open_till_session", till="Back", float_counted="50.00")["number"]
    returned = c.play("return_counter_sale", sale=sale["number"], tender="card",
                      items=[dict(item="Gift Wrap", quantity="1")])
    assert returned["session"] == second and returned["account"] == "1015"
    assert (session_row(c, second)["card_refunds"], session_row(c, second)["net_card_total"]) == ("10.80", "-10.80")
    assert (session_row(c, first)["card_refunds"], session_row(c, first)["card_total"]) == (
        old_close["card_refunds"], "20.00")
    assert derived(engine, first)["card_refunds"] == "0.00"
    with engine.connect() as conn:
        credit = {number: sum(Decimal(r.credit) for r in rows if r.number == number) for number in ("1015", "1016")
                  for rows in [conn.execute(select(models.account.c.number, models.ledger_entry.c.credit).select_from(
                      models.ledger_entry.join(models.account, models.account.c.id == models.ledger_entry.c.account_id))
                      .where(models.account.c.number.in_(("1015", "1016")))).all()]}
    assert credit == {"1015": Decimal("10.80"), "1016": Decimal("0")}


def test_return_over_midnight_counts_once_in_the_session_that_stayed_open(engine):
    c = Counter(engine).start()
    sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="3", rate="10")]))["data"]
    later_day(engine, sale)
    out = c.play("return_counter_sale", sale=sale["number"], tender="cash", items=[dict(item="Gift Wrap", quantity="1")])
    assert out["session"] == c.session
    row = session_row(c, c.session)
    assert (row["cash_sales"], row["cash_refunds"], row["expected"]) == ("32.40", "10.80", "121.60")
    assert c.play("close_till_session", session=c.session, counted_cash="121.60")["difference"] == "0.00"


def test_no_open_session_asks_for_one_and_two_ask_which(engine):
    c = two_tills(engine)
    sale, first, _ = sold_and_closed(c)
    out = c.act("return_counter_sale", sale=sale["number"], tender="cash", everything=True)
    assert (out["code"], out["text"]) == ("pos_no_session", "Open a till session first.")
    back = c.play("open_till_session", till="Back", float_counted="50.00")["number"]
    one = c.act("return_counter_sale", sale=sale["number"], tender="cash", everything=True)
    assert {row["label"]: row["value"] for row in one["rows"]}["Session"].endswith(f"Money leaves session {back}.")
    side = c.play("open_till_session", till="Side", float_counted="50.00")["number"]
    ask = c.act("return_counter_sale", sale=sale["number"], tender="cash", everything=True)
    assert ask["code"] == "pos_return_session_ambiguous"
    assert [choice["label"] for choice in ask["choices"]] == [back, side]
    named = c.act("return_counter_sale", sale=sale["number"], tender="cash", everything=True, session=side)
    assert {row["label"]: row["value"] for row in named["rows"]}["Session"].endswith(f"Money leaves session {side}.")
    shut = c.act("return_counter_sale", sale=sale["number"], tender="cash", everything=True, session=first)
    assert shut["code"] == "pos_session_closed"
    # the till of the sale opens again: its own session takes the return, with no question
    front = c.play("open_till_session", till="Front", float_counted="60.00")["number"]
    own = c.act("return_counter_sale", sale=sale["number"], tender="cash", everything=True)
    assert {row["label"]: row["value"] for row in own["rows"]}["Session"].endswith(f"Money leaves session {front}.")


def test_money_left_on_the_tender_is_checked_before_the_session(engine):
    c = two_tills(engine)
    sale, first, _ = sold_and_closed(c, card="5.00", tendered="27.40")
    # no session is open, and the card paid less than the return: the words about the money come first
    out = c.act("return_counter_sale", sale=sale["number"], tender="card", everything=True)
    assert out["code"] == "pos_refund_over_tender"
    assert out["text"] == "The card paid 5.00 on this sale; the return comes to 32.40."
    # within the card the session decides
    out = c.act("return_counter_sale", sale=sale["number"], tender="card", items=[dict(item="Gift Wrap", quantity="0.4")])
    assert (out["code"], out["text"]) == ("pos_no_session", "Open a till session first.")


def test_old_return_rows_read_the_same_after_the_session_column(engine):
    """A return with no session of its own was paid in the session of its sale, as every return was."""
    from erpclaw_pos import tables as pt
    from erpclaw_pos.migrations.versions import pos_0003_return_session as paying

    c = Counter(engine).start()
    sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="3", rate="10")]))["data"]
    c.play("return_counter_sale", sale=sale["number"], tender="cash", items=[dict(item="Gift Wrap", quantity="1")])
    with engine.begin() as conn:  # a return of the old kind holds no session
        conn.execute(pt.sale_return.update().values(session_id=None))
    before = (c.read("list_till_sessions"), derived(engine, c.session), c.read("get_counter_sale", sale=sale["number"]))
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        paying.downgrade()
        paying.upgrade()
    after = (c.read("list_till_sessions"), derived(engine, c.session), c.read("get_counter_sale", sale=sale["number"]))
    assert after == before
    assert before[1]["cash_refunds"] == "10.80" and before[1]["expected"] == "121.60"
    with engine.begin() as conn:
        assert conn.scalar(select(pt.sale_return.c.session_id)) is None
    # the books go on: a new return holds its session, and the close counts both once
    c.play("return_counter_sale", sale=sale["number"], tender="cash", items=[dict(item="Gift Wrap", quantity="1")])
    with engine.begin() as conn:
        assert sorted(x is None for x in conn.scalars(select(pt.sale_return.c.session_id))) == [False, True]
    assert derived(engine, c.session)["cash_refunds"] == "21.60"


def test_the_receipt_of_a_later_day_return_carries_the_return_day_and_the_paying_till(engine):
    from erpclaw_core.documents.registry import resolve

    c = two_tills(engine)
    sale, first, _ = sold_and_closed(c)
    later_day(engine, sale)
    c.play("open_till_session", till="Back", float_counted="50.00")
    returned = c.play("return_counter_sale", sale=sale["number"], tender="cash", items=[dict(item="Gift Wrap", quantity="1")])
    with engine.connect() as conn:
        receipt = resolve(company_ctx(conn), returned["receipt"])
    assert receipt.date == date.fromisoformat(sale["date"])
    assert receipt.date != date.fromisoformat(sale["date"]) - timedelta(days=1)
    assert receipt.references[0] == "Back" and sale["till"] != "Back"


def ledger_sums(engine):
    """Debit and credit sums of the drawer accounts and the rounding loss."""
    from erpclaw_core import models

    with engine.connect() as conn:
        rows = conn.execute(select(models.account.c.number, models.ledger_entry.c.debit,
                                   models.ledger_entry.c.credit).select_from(
            models.ledger_entry.join(models.account, models.account.c.id == models.ledger_entry.c.account_id))
            .where(models.account.c.number.in_(("1010", "1011", "6511")))).all()
    return {n: (sum(Decimal(r.debit) for r in rows if r.number == n), sum(Decimal(r.credit) for r in rows if r.number == n))
            for n in ("1010", "1011", "6511")}


def test_cash_return_rounds_to_the_step_and_accounts_of_the_drawer_that_pays(engine):
    c = two_tills(engine)
    sale = c.approve(c.sale(lines=[dict(item="Gift Wrap", quantity="3", rate="10.05")], cash_tendered="40.00"))["data"]
    c.play("close_till_session", session=c.session, counted_cash="140.00")
    c.play("change_till", **(BACK | dict(cash_step="0.10")))
    later_day(engine, sale)
    second = c.play("open_till_session", till="Back", float_counted="50.00")["number"]
    before = ledger_sums(engine)
    out = c.play("return_counter_sale", sale=sale["number"], tender="cash", items=[dict(item="Gift Wrap", quantity="1")])
    assert (out["refund"], out["payout"], out["rounding"], out["session"]) == ("10.85", "10.90", "0.05", second)
    after = ledger_sums(engine)
    moved = {n: tuple(a - b for a, b in zip(after[n], before[n])) for n in after}
    assert moved == {"1010": (0, 0), "1011": (0, Decimal("10.90")), "6511": (Decimal("0.05"), 0)}
    assert session_row(c, second)["expected"] == "39.10"
