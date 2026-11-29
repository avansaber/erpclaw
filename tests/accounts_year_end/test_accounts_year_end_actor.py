"""The actor is the approving person again; the open mode is a mark of its own.

Before, ``actor="open mode"`` went to the approval in the open mode, so the
commit ran as "open mode": ``lock_periods`` and ``open_fiscal_year`` refused
``no_principal``, and the books stored "open mode" as the person who acted.
Now the commit runs as the approving person in every mode -- the door takes
the mode separately (``door.approve``'s ``open_mode`` flag, which is how the
open page and the signed-in page differ at approval) -- and the commit's
audit row says "open mode" in its actor with the mark in its own field of
its detail, written in the same transaction as the approval.
"""
from __future__ import annotations

import json

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m

from year_end_books import books, owner, period_statuses, ready_2026, year_row  # noqa: F401


def _audit(books, card_id: str) -> list:
    with books.connect() as conn:
        return list(conn.execute(select(
            m.audit_log.c.actor, m.audit_log.c.action, m.audit_log.c.detail).where(
            m.audit_log.c.approval_id == card_id)).all())


def test_lock_periods_open_mode_commits_and_marks_the_record(books, owner):
    card = door.act(books, "lock_periods", {"through": "2025-12-31"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner, open_mode=True)
    assert posted["kind"] == "posted", posted
    assert posted["approved_by"] == "owner"
    assert period_statuses(books, 2025) == ["locked"] * 12
    rows = _audit(books, card["card_id"])
    assert len(rows) == 1
    assert rows[0].action == "commit:lock_periods"
    assert rows[0].actor == "owner"
    assert json.loads(rows[0].detail)["open_mode"] == "open mode"


def test_lock_periods_signed_in_commits_without_a_mark(books, owner):
    card = door.act(books, "lock_periods", {"through": "2025-12-31"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert period_statuses(books, 2025) == ["locked"] * 12
    rows = _audit(books, card["card_id"])
    assert len(rows) == 1
    assert rows[0].actor == "owner"
    assert "open_mode" not in json.loads(rows[0].detail)


def test_open_fiscal_year_open_mode_commits_and_marks_the_record(books, owner):
    card = door.act(books, "open_fiscal_year", {}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner, open_mode=True)
    assert posted["kind"] == "posted", posted
    assert year_row(books, 2028)["label"] == 2028
    assert period_statuses(books, 2028) == ["open"] * 12
    rows = [r for r in _audit(books, card["card_id"]) if r.action == "commit:open_fiscal_year"]
    assert len(rows) == 1
    assert rows[0].actor == "owner"
    assert json.loads(rows[0].detail)["open_mode"] == "open mode"
    own = [r for r in _audit(books, card["card_id"]) if r.action == "open_fiscal_year"]
    assert len(own) == 1
    assert own[0].actor == "owner"


def test_open_fiscal_year_signed_in_commits_without_a_mark(books, owner):
    card = door.act(books, "open_fiscal_year", {}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert year_row(books, 2028)["label"] == 2028
    rows = [r for r in _audit(books, card["card_id"]) if r.action == "commit:open_fiscal_year"]
    assert len(rows) == 1
    assert rows[0].actor == "owner"
    assert "open_mode" not in json.loads(rows[0].detail)


def test_close_year_open_mode_names_the_person_in_created_by_and_closed_by(books, owner):
    ready_2026(books)
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner, open_mode=True)
    assert posted["kind"] == "posted", posted
    with books.connect() as conn:
        fy2026 = conn.execute(select(m.fiscal_year.c.id).where(
            m.fiscal_year.c.label == 2026)).scalar_one()
        close = conn.execute(select(m.fiscal_year_close).where(
            m.fiscal_year_close.c.fiscal_year_id == fy2026)).mappings().one()
        assert close["closed_by"] == "owner" and close["closed_at"] is not None
        created_by = conn.execute(select(m.posting.c.created_by).where(
            m.posting.c.id == close["closing_posting_id"])).scalar_one()
        assert created_by == "owner"
    rows = _audit(books, card["card_id"])
    assert len(rows) == 1
    assert rows[0].action == "commit:close_year"
    assert rows[0].actor == "owner"
    assert json.loads(rows[0].detail)["open_mode"] == "open mode"


def test_failed_open_approval_writes_no_record(books, owner):
    card = door.act(books, "lock_periods", {"through": "2025-12-31"}, owner)
    assert card["kind"] == "card", card
    out = door.approve(books, card["card_id"], "wrong", owner, open_mode=True)
    assert out["kind"] == "refusal"
    assert _audit(books, card["card_id"]) == []
    assert period_statuses(books, 2025) == ["open"] * 12
