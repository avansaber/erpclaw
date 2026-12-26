"""The undo of a freight takes its money back from where it is now: the places that hold its goods, and cost of
goods for the goods that left. Refused while the money lies in a product that a build made with it.

10 Widget at 2.00 and a freight of 10.00, so 1.00 for each unit; 4 moved to Second Store (its own stock account),
3 of them sold. The undo takes 6.00 out of Main Warehouse, 1.00 out of Second Store and 3.00 out of cost of goods.
Goods of that sale that come back come back at the cost they left with, less the freight taken back from them, and
the sale itself can no longer be cancelled.
"""
from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal

from landed_cost_books import (TODAY, book_figures, check_ok, company, extra_stock_account, figures, head_of, make_item,
                               make_warehouse, play, propose, receive_gr, record_bill, sell, setup_books)
from landed_cost_reversal_books import balance

BACK = {"landed_cost": "LC-2026-00001"}
BILL1 = "BILL-2026-00001"
MAIN, SECOND = "Main Warehouse", "Second Store"


def _freight(engine, cid, receipts: list[str], charge: str) -> None:
    record_bill(engine, cid, [{"account": "6010", "amount": charge}])
    assert play(engine, cid, {"receipts": receipts, "charge": charge, "bill": BILL1})[1].data["number"] == \
        "LC-2026-00001"


def _move(engine, cid, item: str, qty: str) -> None:
    play(engine, cid, {"source": MAIN, "target": SECOND, "lines": [{"item": item, "quantity": qty}]}, "move_stock")


def _refusal(engine, cid, args: dict, contract: str) -> Refusal:
    with pytest.raises(Refusal) as caught:
        propose(engine, cid, args, contract)
    return caught.value


def _moved_posting(engine, cid) -> tuple[str, list[tuple[str, str, str]]]:
    """The posting of the undo that moves money between stock and cost of goods: the number the books show for it,
    and its lines (account number, side, amount), sorted."""
    from sqlalchemy import select

    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx
    from erpclaw_core.voucher_numbers import VoucherNumbersIn, VoucherPair
    from erpclaw_stock import numbers

    with engine.connect() as conn:
        posting = conn.execute(select(m.posting).where(
            m.posting.c.company_id == cid, m.posting.c.voucher_type == "stock_landed_cost_moved")).mappings().one()
        lines = sorted((conn.execute(select(m.account.c.number).where(m.account.c.id == r["account_id"])).scalar_one(),
                        "debit" if r["debit"] else "credit", format(r["debit"] or r["credit"], "f"))
                       for r in conn.execute(select(m.ledger_entry).where(
                           m.ledger_entry.c.posting_id == posting["id"])).mappings())
        found = numbers.voucher_numbers_fn(company_ctx(conn, company_id=cid), VoucherNumbersIn(pairs=[
            VoucherPair(voucher_type="stock_landed_cost_moved", voucher_id=posting["voucher_id"])]))
    return found["numbers"][0]["number"], lines


def _moved_and_sold(engine, cid, method: str) -> str:
    """10 Widget at 2.00, freight 10.00, 4 moved to Second Store, 3 of them sold: the invoice's number."""
    setup_books(engine, cid, method=method)
    make_warehouse(engine, cid, SECOND, extra_stock_account(engine, cid, "1310", "Second Stock"))
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])[1].data["number"]
    _freight(engine, cid, [receipt], "10.00")
    _move(engine, cid, "Widget", "4")
    invoice = sell(engine, cid, "Widget", "3", "5.00", warehouse=SECOND)[1].data["number"]
    assert head_of(engine, cid, "Widget", MAIN) == ("6", "18.00")
    assert head_of(engine, cid, "Widget", SECOND) == ("1", "3.00")
    assert balance(engine, cid, "5100") == "9.00"
    return invoice


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_freight_moved_and_sold_comes_back_from_where_it_is_and_everything_adds_up_to_zero(engine, method):
    cid = company(engine)
    invoice = _moved_and_sold(engine, cid, method)

    card = propose(engine, cid, BACK, "reverse_landed_cost")

    assert card.status == "card", card.text
    said = dict(card.card["lines"])["Back to freight"]
    assert said == "10.00 USD: 6.00 from Main Warehouse, 1.00 from Second Store, 3.00 from cost of goods"
    assert figures(card, "Back to freight") == ["10.00", "6.00", "1.00", "3.00"]
    assert sorted(book_figures(card)) == ["1.00", "10.00", "3.00", "6.00"]

    out = play(engine, cid, BACK, "reverse_landed_cost")[1]

    assert out.text == ("Reversed LC-2026-00001: back to freight 10.00 USD: 6.00 from Main Warehouse, 1.00 from "
                        "Second Store, 3.00 from cost of goods.")
    assert [(a["what"], a["of"], a["value"]) for a in out.amounts] == [
        ("back_to_freight", "LC-2026-00001", "10.00"), ("from_stock", MAIN, "6.00"), ("from_stock", SECOND, "1.00"),
        ("from_cost_of_goods", "LC-2026-00001", "3.00")]
    assert head_of(engine, cid, "Widget", MAIN) == ("6", "12.00")
    assert head_of(engine, cid, "Widget", SECOND) == ("1", "2.00")
    assert balance(engine, cid, "5100") == "6.00"
    assert balance(engine, cid, "6010") == "10.00"  # the bill, as if no freight was ever spread
    check_ok(engine, cid)
    assert _moved_posting(engine, cid) == (
        "LC-2026-00001", [("1300", "debit", "4.00"), ("1310", "credit", "1.00"), ("5100", "credit", "3.00")])

    play(engine, cid, {"invoice": invoice, "items": [{"item": "Widget", "quantity": "3"}]}, "create_credit_note")

    # the goods come back at the cost they left with less the freight taken back: as if there was no freight
    assert head_of(engine, cid, "Widget", SECOND) == ("4", "8.00")
    assert balance(engine, cid, "1300") == "12.00"
    assert balance(engine, cid, "1310") == "8.00"
    assert balance(engine, cid, "5100") == "0.00"
    assert balance(engine, cid, "6010") == "10.00"
    check_ok(engine, cid)


def test_a_line_of_the_undo_that_moved_money_is_not_moved_and_the_words_name_the_freight(engine):
    from sqlalchemy import select

    from erpclaw_core import models as m

    cid = company(engine)
    _moved_and_sold(engine, cid, "fifo")
    play(engine, cid, BACK, "reverse_landed_cost")
    with engine.connect() as conn:
        seq, posting_id = conn.execute(select(m.posting.c.seq, m.posting.c.id).where(
            m.posting.c.company_id == cid, m.posting.c.voucher_type == "stock_landed_cost_moved")).one()
        line = conn.execute(select(m.ledger_entry.c.line_no).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting_id, m.account.c.number == "5100")).scalar_one()

    refused = _refusal(engine, cid, {"voucher": str(seq), "line": line, "account": "6010"},
                       "recategorize_transaction")

    assert refused.code == "already_reversed", refused.message
    assert refused.message == ("This belongs to LC-2026-00001, which is already undone. Add the freight again with "
                               "the right bill.")


def test_goods_a_count_found_while_the_freight_was_in_keep_their_cost(engine):
    # Average cost: 10 at 2.00 and a freight of 5.00 (2.50 each), a count finds 2 more at 2.50, 6 are sold. The undo
    # takes back what the freight still holds in the place and in the sale: the found units keep the cost they
    # were found at, so the place holds 12.50 (without the freight it would be 12.00).
    cid = company(engine)
    setup_books(engine, cid, method="moving_average")
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])[1].data["number"]
    _freight(engine, cid, [receipt], "5.00")
    play(engine, cid, {"lines": [{"item": "Widget", "warehouse": MAIN, "counted": "12"}]}, "record_stock_count")
    assert head_of(engine, cid, "Widget", MAIN) == ("12", "30.00")
    sell(engine, cid, "Widget", "6", "5.00")

    card = propose(engine, cid, BACK, "reverse_landed_cost")

    assert dict(card.card["lines"])["Back to freight"] == (
        "5.00 USD: 2.50 from Main Warehouse, 2.50 from cost of goods")
    play(engine, cid, BACK, "reverse_landed_cost")
    assert head_of(engine, cid, "Widget", MAIN) == ("6", "12.50")
    check_ok(engine, cid)


def test_after_the_undo_the_delivery_whose_place_only_held_the_freight_can_be_undone(engine):
    # Two deliveries in two places, one freight over both; goods of the second are sold. The undo cuts the first
    # place by what the freight put there, so its delivery can be undone after it.
    cid = company(engine)
    setup_books(engine, cid, method="fifo")
    make_warehouse(engine, cid, SECOND)
    first = receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])[1].data["number"]
    second = receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}],
                        warehouse=SECOND)[1].data["number"]
    _freight(engine, cid, [first, second], "20.00")
    sell(engine, cid, "Widget", "4", "5.00", warehouse=SECOND)

    out = play(engine, cid, BACK, "reverse_landed_cost")[1]

    assert out.text.endswith("20.00 USD: 10.00 from Main Warehouse, 6.00 from Second Store, 4.00 from cost of goods.")
    play(engine, cid, {"delivery": first}, "reverse_goods_received")
    assert head_of(engine, cid, "Widget", MAIN) == ("0", "0.00")
    assert head_of(engine, cid, "Widget", SECOND) == ("6", "12.00")
    check_ok(engine, cid)


def test_after_the_undo_of_a_freight_on_sold_goods_its_bill_can_be_cancelled(engine):
    cid = company(engine)
    setup_books(engine, cid, method="fifo")
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])[1].data["number"]
    _freight(engine, cid, [receipt], "10.00")
    sell(engine, cid, "Widget", "4", "5.00")
    assert _refusal(engine, cid, {"bill": BILL1}, "cancel_bill").code

    play(engine, cid, BACK, "reverse_landed_cost")
    play(engine, cid, {"bill": BILL1}, "cancel_bill")

    assert head_of(engine, cid, "Widget", MAIN) == ("6", "12.00")
    assert balance(engine, cid, "6010") == "0.00"
    assert balance(engine, cid, "5100") == "8.00"
    check_ok(engine, cid)


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_a_sale_whose_freight_was_undone_cannot_be_cancelled_and_a_credit_note_takes_the_goods_back(engine, method):
    cid = company(engine)
    setup_books(engine, cid, method=method)
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])[1].data["number"]
    _freight(engine, cid, [receipt], "10.00")
    invoice = sell(engine, cid, "Widget", "4", "5.00")[1].data["number"]
    play(engine, cid, BACK, "reverse_landed_cost")
    assert head_of(engine, cid, "Widget", MAIN) == ("6", "12.00")

    refused = _refusal(engine, cid, {"invoice": invoice}, "cancel_invoice")

    assert refused.code == "not_latest", refused.message
    assert "LC-2026-00001 was undone after this sale, so the sale can no longer be cancelled. Issue a credit note " \
           "to take the goods back." in refused.message
    play(engine, cid, {"invoice": invoice, "items": [{"item": "Widget", "quantity": "1"}]}, "create_credit_note")
    assert head_of(engine, cid, "Widget", MAIN) == ("7", "14.00")
    play(engine, cid, {"invoice": invoice, "items": [{"item": "Widget", "quantity": "3"}]}, "create_credit_note")
    assert head_of(engine, cid, "Widget", MAIN) == ("10", "20.00")
    assert balance(engine, cid, "5100") == "0.00"
    check_ok(engine, cid)


def _box(engine, cid, method: str) -> None:
    make_item(engine, cid, "Box", rate="50.00", method=method)
    play(engine, cid, {"finished_item": "Box", "warehouse": MAIN, "lines": [{"component": "Widget", "qty": "1"}]},
         "mfg_bom_save")


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_freight_a_build_carried_into_a_product_waits_for_the_take_apart(engine, method):
    # A part at 5.00 with a freight of 5.00 made into the first Box, a part at 2.00 made into the second. The undo
    # names the build; after the first Box is taken apart it works: part 5.00, Box 2.00, as without the freight.
    cid = company(engine)
    setup_books(engine, cid, method=method)
    _box(engine, cid, method)
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "1", "rate": "5.00"}])[1].data["number"]
    _freight(engine, cid, [receipt], "5.00")
    play(engine, cid, {"item": "Box", "quantity": "1"}, "build_kit")
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "1", "rate": "2.00"}], day=TODAY)
    play(engine, cid, {"item": "Box", "quantity": "1"}, "build_kit")
    assert head_of(engine, cid, "Box", MAIN) == ("2", "12.00")

    refused = _refusal(engine, cid, BACK, "reverse_landed_cost")

    assert refused.code == "landed_cost_in_product", refused.message
    assert refused.message == ("LC-2026-00001 is in the cost of 1 Box from KB-2026-00001. "
                               "Take KB-2026-00001 apart first.")
    play(engine, cid, {"build": "KB-2026-00001", "quantity": "1"}, "unbuild_kit")
    out = play(engine, cid, BACK, "reverse_landed_cost")[1]
    assert out.text == "Reversed LC-2026-00001: back to freight 5.00 USD: 5.00 from Main Warehouse."
    assert head_of(engine, cid, "Widget", MAIN) == ("1", "5.00")
    assert head_of(engine, cid, "Box", MAIN) == ("1", "2.00")
    assert balance(engine, cid, "6010") == "5.00"
    check_ok(engine, cid)


def test_freight_in_a_product_that_was_sold_stays(engine):
    cid = company(engine)
    setup_books(engine, cid, method="fifo")
    _box(engine, cid, "fifo")
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "2", "rate": "5.00"}])[1].data["number"]
    _freight(engine, cid, [receipt], "4.00")
    play(engine, cid, {"item": "Box", "quantity": "1"}, "build_kit")
    invoice = sell(engine, cid, "Box", "1", "20.00")[1].data["number"]

    refused = _refusal(engine, cid, BACK, "reverse_landed_cost")

    assert refused.code == "landed_cost_in_product", refused.message
    assert refused.message == f"1 Box with this freight were sold on {invoice}, so LC-2026-00001 stays."


def test_freight_in_a_product_that_was_written_off_stays_and_the_words_say_it_left(engine):
    cid = company(engine)
    setup_books(engine, cid, method="fifo")
    _box(engine, cid, "fifo")
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "2", "rate": "5.00"}])[1].data["number"]
    _freight(engine, cid, [receipt], "4.00")
    play(engine, cid, {"item": "Box", "quantity": "1"}, "build_kit")
    written = play(engine, cid, {"item": "Box", "quantity": "1", "warehouse": MAIN, "reason": "broken"},
                   "write_off_stock")[1].data["number"]

    refused = _refusal(engine, cid, BACK, "reverse_landed_cost")

    assert refused.code == "landed_cost_in_product", refused.message
    assert refused.message == f"1 Box with this freight left on {written}, so LC-2026-00001 stays."


def test_freight_put_on_a_product_after_its_build_can_be_undone_after_the_product_is_sold(engine):
    cid = company(engine)
    setup_books(engine, cid, method="fifo")
    _box(engine, cid, "fifo")
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "2", "rate": "5.00"}])[1].data["number"]
    play(engine, cid, {"item": "Box", "quantity": "2"}, "build_kit")
    _freight(engine, cid, [receipt], "4.00")  # on the two Box that hold the Widget
    assert head_of(engine, cid, "Box", MAIN) == ("2", "14.00")
    sell(engine, cid, "Box", "1", "20.00")

    out = play(engine, cid, BACK, "reverse_landed_cost")[1]

    assert out.text == ("Reversed LC-2026-00001: back to freight 4.00 USD: 2.00 from Box in Main Warehouse, 2.00 "
                        "from cost of goods.")
    assert head_of(engine, cid, "Box", MAIN) == ("1", "5.00")
    check_ok(engine, cid)
