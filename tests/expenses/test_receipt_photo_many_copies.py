"""The same receipt photo kept with many expenses: the warning on a new card names five and counts the rest."""
from __future__ import annotations

from erpclaw_core import door

from tests.expenses.test_receipt_photo import JPG_PLAIN, _fields, _hold, books  # noqa: F401  (books is the fixture)


def test_a_photo_kept_with_eight_expenses_warns_with_five_and_a_count(books):
    eng, owner = books
    for n in range(8):
        _hold(eng, f"receipt-{n}.jpg", JPG_PLAIN)
        card = door.act(eng, "record_expense", _fields(amount_read="23.47", receipt=f"receipt-{n}.jpg"), owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    _hold(eng, "receipt-again.jpg", JPG_PLAIN)
    again = door.act(eng, "record_expense", _fields(amount_read="23.47", receipt="receipt-again.jpg"), owner)
    assert again["kind"] == "card", again
    said = [w for w in again["warnings"] if w.startswith("The same receipt photo is already kept with")]
    assert said == ["The same receipt photo is already kept with EXP-2026-00001, EXP-2026-00002, EXP-2026-00003, "
                    "EXP-2026-00004, EXP-2026-00005 and 3 more."]



def test_eight_photos_sent_and_not_kept_are_named_five_with_the_count(books):
    eng, owner = books
    for n in range(8):
        _hold(eng, f"photo-{n}.jpg", JPG_PLAIN + bytes([n]))
    card = door.act(eng, "record_expense", _fields(amount="23.47"), owner)
    assert card["kind"] == "card", card
    said = [w for w in card["warnings"] if w.startswith("You sent a photo that this card does not keep")]
    assert len(said) == 1
    assert said[0].count(".jpg") == 5 and said[0].endswith(" and 3 more.")
