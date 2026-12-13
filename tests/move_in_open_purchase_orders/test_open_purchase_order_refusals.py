"""What an open purchase order card refuses: goods received or billed before the move, an old number used twice,
a card after the sign-off, and every order check a new order runs. Each refusal writes no order."""
from __future__ import annotations

from datetime import date

from open_purchase_order_books import (BOARD, BOARDS, FREIGHT, books, card_of, open_order, order_count,  # noqa: F401
                                       refused, run, values)

BY_HAND = "Only an order with nothing received or billed yet comes in here; enter this order by hand."


def test_an_order_part_received_before_the_move_is_refused(books):
    eng, owner = books
    out = refused(eng, owner, open_order([{**BOARDS[0], "received_before_move": "4"}]))
    assert (out["code"], out["field"]) == ("received_before_move", "items.0.received_before_move")
    assert out["text"] == f"4 Circuit Board arrived before the move. {BY_HAND}"
    assert order_count(eng) == 0


def test_an_order_part_billed_before_the_move_is_refused(books):
    eng, owner = books
    out = refused(eng, owner, open_order([{**BOARDS[0], "billed_before_move": "4"}]))
    assert (out["code"], out["field"]) == ("billed_before_move", "items.0.billed_before_move")
    assert out["text"] == f"4 Circuit Board were billed before the move. {BY_HAND}"
    assert order_count(eng) == 0
    card = card_of(eng, owner, open_order([{**BOARDS[0], "received_before_move": "0", "billed_before_move": "0"}]))
    assert values(card, "Item") == ["10 x Circuit Board @ 30.00 = 300.00"]
    assert values(card, "Total") == ["300.00 USD"]
    assert card["warnings"] == []


def test_an_old_number_imports_once(books):
    eng, owner = books
    run(eng, owner, open_order(BOARDS))
    out = refused(eng, owner, open_order(BOARDS))
    assert out["code"] == "import_ref_used"
    assert out["text"] == "Open order OLD-PO-7 is already imported as PO-2026-00001."
    run(eng, owner, open_order(BOARDS, ref=" OLD-PO-8 "))
    out = refused(eng, owner, open_order(BOARDS, ref="OLD-PO-8"))
    assert out["code"] == "import_ref_used"
    assert out["text"] == "Open order OLD-PO-8 is already imported as PO-2026-00002."
    assert order_count(eng) == 2


def test_a_card_after_the_sign_off_is_refused(books):
    from move_in_support import plant_signoff

    eng, owner = books
    plant_signoff(eng, signed_on=date(2026, 2, 15))
    out = refused(eng, owner, open_order(BOARDS))
    assert out["code"] == "movein_signed_off", out
    assert order_count(eng) == 0


def test_the_order_checks_of_create_hold(books):
    eng, owner = books
    assert refused(eng, owner, open_order(BOARDS, supplier="Nobody Ltd"))["code"] == "supplier_unknown"
    out = refused(eng, owner, open_order([{"item": "Gold Bar", "quantity": "1", "rate": "5.00"}]))
    assert out["code"] == "item_unknown"
    out = refused(eng, owner, open_order([{"item": FREIGHT, "quantity": "1", "rate": "60.00"}]))
    assert (out["code"], out["field"]) == ("account_missing", "items.0.account")
    out = refused(eng, owner, open_order([{**BOARDS[0], "account": "5120"}]))
    assert (out["code"], out["field"]) == ("account_on_stock_line", "items.0.account")
    from erpclaw_core import door
    card = door.act(eng, "change_supplier", {"supplier": "Elm Bearing Foundry", "on_hold": True}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    out = refused(eng, owner, open_order(BOARDS))
    assert out["code"] == "supplier_blocked"
    assert out["text"] == "Elm Bearing Foundry is on hold, so no order can be made."
    assert order_count(eng) == 0
