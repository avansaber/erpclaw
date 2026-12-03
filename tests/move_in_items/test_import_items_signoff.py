"""Items mix freely with the move: a signed-off move still takes an items file.

A file that posts still refuses after the sign-off; an items file posts
nothing, so it imports. The batch it records is found by its kind.
"""
from __future__ import annotations

from datetime import date

import pytest

from erpclaw_core.common import Refusal, company_ctx
from erpclaw_move_in import batches
from move_in_items_fixtures import (ITEMS_CSV, ITEMS_FILE, fresh_books, hold_csv, item_fields, play,
                                    plant_signoff)


@pytest.fixture
def books(monkeypatch):
    with fresh_books(monkeypatch) as pair:
        yield pair


def test_an_items_file_imports_after_the_signoff(books):
    eng, owner = books
    plant_signoff(eng, date(2026, 2, 15), moved="0.00")
    with eng.connect() as conn:
        with pytest.raises(Refusal) as caught:
            batches.refuse_if_signed_off(company_ctx(conn))
    assert caught.value.code == "movein_signed_off"
    hold_csv(eng, owner["name"], ITEMS_FILE, ITEMS_CSV)
    _card, posted = play(eng, owner, "import_movein_items", item_fields())
    assert posted["data"] == {"batch": 1, "count": 3}
    with eng.connect() as conn:
        found = batches.find_batch(company_ctx(conn), "items")
    assert found is not None
    assert (found["number"], found["kind"], found["file_name"]) == (1, "items", ITEMS_FILE)
    assert found["state"] == "committed"
