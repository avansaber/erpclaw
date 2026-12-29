"""Deliveries and bills entered by hand: named when all accounts tie, and as the one cause when all that differs."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from movein_flow import (BALANCES_MAP_LOWER, START, _account_ids, move_books, record_balances, verify)
from test_verify_edges import record_masters_and_invoices

assert move_books is not None  # the shared books fixture

HAND = ("Deliveries and bills that you entered by hand are not part of the move, so they are not counted here: "
        "60.00 on 1300, 60.00 on 2100.")


def _file(eng, owner, rows: list[tuple]) -> None:
    """The list of balances: (account, debit, credit, role); it is balanced by the rows given."""
    debit = sum((Decimal(r[1]) for r in rows if r[1]), Decimal("0"))
    credit = sum((Decimal(r[2]) for r in rows if r[2]), Decimal("0"))
    text = "account,debit,credit\n" + "".join(f"{n},{d or ''},{c or ''}\n" for n, d, c, _ in rows)
    record_balances(eng, "balances-tb.csv", text, rows, owner["name"], column_map=BALANCES_MAP_LOWER,
                    debit=format(debit, "f"), credit=format(credit, "f"), plug="0.00")


def _goods_by_hand(eng, amount: str = "60.00") -> None:
    """A delivery taken by hand: stock up, a payable up. It has no line on 1910, so it is not part of the move."""
    ids = _account_ids(eng)
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        supplier = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.name == "Initech Supply")).scalar_one()
        ledger.post(ctx, START, "stock_goods_received", "HAND-GR-1", [
            ledger.Line(ids["1300"], debit=Decimal(amount)),
            ledger.Line(ids["2100"], credit=Decimal(amount), party_id=supplier)],
            memo="A delivery entered by hand")


def _sign_off(eng, owner) -> dict:
    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    return card


def test_all_accounts_tie_and_goods_by_hand_are_named_and_the_check_is_true(move_books):
    eng, owner = move_books
    record_masters_and_invoices(eng, owner)
    _file(eng, owner, [("1200", "2450.50", None, "check"), ("1300", "0.00", None, "check"),
                       ("2100", None, "0.00", "check"), ("3900", None, "2450.50", "posted")])
    _goods_by_hand(eng)
    read = verify(eng, owner)
    assert read["data"]["matches"] is True and read["data"]["ready"] is True
    assert read["text"].startswith(
        "Everything matches. 1910 Temporary Opening holds 2,450.50, and the sign-off clears it. "
        "That is open invoices of 2,450.50. ")
    assert HAND in read["text"]
    assert read["data"]["by_hand"] == [{"account": "1300", "amount": "60.00"},
                                       {"account": "2100", "amount": "60.00"}]
    assert "60.00 that you entered by hand" not in read["text"] and "differs" not in read["text"]
    # The named amounts stand in the order of the text.
    assert [(a["what"], a["of"]) for a in read["amounts"] if a["what"] == "by_hand"] == [
        ("by_hand", "1300"), ("by_hand", "2100")]
    # The sign-off card has nothing to add, and after it nothing by hand is named twice or at all.
    assert _sign_off(eng, owner)["warnings"] == []
    after = verify(eng, owner)
    assert after["data"]["matches"] is True
    assert "entered by hand" not in after["text"] and "by_hand" not in after["data"]


def test_the_move_without_hand_entries_names_none_when_all_tie(move_books):
    eng, owner = move_books
    record_masters_and_invoices(eng, owner)
    _file(eng, owner, [("1200", "2450.50", None, "check"), ("3900", None, "2450.50", "posted")])
    read = verify(eng, owner)
    assert read["data"]["matches"] is True
    assert "entered by hand" not in read["text"] and "by_hand" not in read["data"]


def _all_by_hand(eng, owner) -> None:
    record_masters_and_invoices(eng, owner)
    _file(eng, owner, [("1200", "2450.50", None, "check"), ("1300", "60.00", None, "check"),
                       ("2100", None, "60.00", "check"), ("3900", None, "2450.50", "posted")])
    _goods_by_hand(eng)


def test_each_difference_is_a_hand_entry_so_the_move_ties_except_them(move_books):
    eng, owner = move_books
    _all_by_hand(eng, owner)
    read = verify(eng, owner)
    assert read["data"]["matches"] is False and read["data"]["ready"] is True
    text = read["text"]
    assert text.startswith(
        "The move ties, except what you entered by hand: 60.00 on 1300 Inventory and 60.00 on 2100 "
        "Accounts Payable. Import nothing more for them. "
        "The sign-off clears 1910 Temporary Opening, 2,450.50 now. ")
    for gone in ("The stock does not equal the stock rows.", "The source totals do not equal the books totals.",
                 "1300 Inventory differs from the source by", "2100 Accounts Payable differs from the source by",
                 "Everything matches"):
        assert gone not in text
    assert "1300 Inventory: source 60.00, books 0.00, and 60.00 that you entered by hand." in text
    assert "2100 Accounts Payable: source -60.00, books 0.00, and 60.00 that you entered by hand." in text
    assert HAND in text
    assert read["data"]["accounts"][1] == {"account": "1300", "source": "60.00", "books": "0.00", "diff": "-60.00"}


def test_the_card_of_the_sign_off_gives_the_reason_of_each_hand_difference(move_books):
    eng, owner = move_books
    _all_by_hand(eng, owner)
    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    warnings = card["warnings"]
    assert ("After the sign-off, 1300 Inventory will still differ from the source: source 60.00, books 0.00, "
            "because you entered 60.00 by hand.") in warnings
    assert ("After the sign-off, 2100 Accounts Payable will still differ from the source: source -60.00, "
            "books 0.00, because you entered 60.00 by hand.") in warnings
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    after = verify(eng, owner)
    # After the sign-off the sentences are the ones of today, and the hand entries are named once.
    assert after["data"]["matches"] is False
    assert after["text"].count("entered by hand") == 1
    assert "1300 Inventory differs from the source." in after["text"]
    assert HAND in after["text"]


def test_one_of_two_differences_by_hand_keeps_the_text_of_today_and_names_the_hand_part_in_its_row(move_books):
    eng, owner = move_books
    record_masters_and_invoices(eng, owner)
    _file(eng, owner, [("1200", "2450.50", None, "check"), ("1300", "60.00", None, "check"),
                       ("6100", "100.00", None, "check"), ("2100", None, "60.00", "check"),
                       ("3900", None, "2550.50", "posted")])
    _goods_by_hand(eng)
    read = verify(eng, owner)
    text = read["text"]
    assert read["data"]["matches"] is False and read["data"]["ready"] is False
    assert "The move ties" not in text
    assert "1300 Inventory differs from the source by 60.00: that is what you entered by hand." in text
    assert "6100 Rent differs from the source." in text
    assert "1300 Inventory: source 60.00, books 0.00, and 60.00 that you entered by hand." in text
    assert "6100 Rent: source 100.00, books 0.00." in text
    assert HAND in text


def test_a_hand_entry_of_another_amount_is_not_named_as_the_cause(move_books):
    eng, owner = move_books
    record_masters_and_invoices(eng, owner)
    _file(eng, owner, [("1200", "2450.50", None, "check"), ("1300", "60.00", None, "check"),
                       ("2100", None, "60.00", "check"), ("3900", None, "2450.50", "posted")])
    _goods_by_hand(eng, "40.00")
    read = verify(eng, owner)
    text = read["text"]
    assert read["data"]["matches"] is False and read["data"]["ready"] is False
    assert "The move ties" not in text and "Deliveries and bills that you entered by hand" not in text
    assert "1300 Inventory differs from the source." in text
    assert "2100 Accounts Payable differs from the source." in text
    # the sentences stay as they are; only the row of each account names the hand part, which is not the difference
    assert "1300 Inventory: source 60.00, books 0.00, and 40.00 that you entered by hand." in text
    assert "2100 Accounts Payable: source -60.00, books 0.00, and 40.00 that you entered by hand." in text
    assert text.count("that you entered by hand") == 2
    assert "by_hand" not in read["data"]
    card = door.act(eng, "movein_sign_off", {}, owner)
    assert card["kind"] == "card", card
    assert not any("by hand" in w for w in card["warnings"])
