"""The audit actor is the approving person, and the year-end approver comes from the approval.

In the open mode the commit's audit row used to carry actor "open mode"; now the
actor is the person (the owner there) and the open-mode mark stays only in
``detail.open_mode``. ``lock_periods`` and ``open_fiscal_year`` used to find
the approver by name (``ctx.actor``); now the commit takes the principal the
approval holds, by the claimed card's id, so a rename between the card and
the approval changes nothing, and ``closed_by`` and ``created_by`` name that
principal.
"""
from __future__ import annotations

import json

from sqlalchemy import select, update

from erpclaw_core import administration, door
from erpclaw_core import models as m

from year_end_books import books, owner, period_statuses, ready_2026, year_row  # noqa: F401
import pytest


def _manager(books, name: str = "manager") -> dict:
    with books.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(
            conn, name, ["view", "draft", "approve", "post", "close_period"], [cid])
    return door.person(books, name)


def _audit(books, card_id: str) -> list:
    with books.connect() as conn:
        return list(conn.execute(select(
            m.audit_log.c.actor, m.audit_log.c.action, m.audit_log.c.detail).where(
            m.audit_log.c.approval_id == card_id)).all())


def _rename(books, old: str, new: str) -> None:
    """Rename a principal straight in the books, as setup: grants untouched."""
    with books.begin() as conn:
        conn.execute(update(m.principal).where(m.principal.c.name == old).values(name=new))


def _close_rows(books, label: int) -> tuple:
    with books.connect() as conn:
        fy = conn.execute(select(m.fiscal_year.c.id).where(
            m.fiscal_year.c.label == label)).scalar_one()
        close = conn.execute(select(m.fiscal_year_close).where(
            m.fiscal_year_close.c.fiscal_year_id == fy)).mappings().one()
        created_by = conn.execute(select(m.posting.c.created_by).where(
            m.posting.c.id == close["closing_posting_id"])).scalar_one()
        return close, created_by


@pytest.mark.postgres_only("roles and grants")
def test_manager_approves_lock_periods_and_is_named(books, owner):
    manager = _manager(books)
    card = door.act(books, "lock_periods", {"through": "2025-12-31"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], manager)
    assert posted["kind"] == "posted", posted
    assert posted["approved_by"] == "manager"
    assert period_statuses(books, 2025) == ["locked"] * 12
    rows = _audit(books, card["card_id"])
    assert len(rows) == 1
    assert rows[0].action == "commit:lock_periods"
    assert rows[0].actor == "manager"
    assert "open_mode" not in json.loads(rows[0].detail)
    with books.connect() as conn:
        approved_by = conn.execute(select(m.approval.c.approved_by).where(
            m.approval.c.id == card["card_id"])).scalar_one()
        assert approved_by == manager["id"]


@pytest.mark.postgres_only("roles and grants")
def test_manager_approves_open_fiscal_year_and_is_named(books, owner):
    manager = _manager(books)
    card = door.act(books, "open_fiscal_year", {}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], manager)
    assert posted["kind"] == "posted", posted
    assert posted["approved_by"] == "manager"
    assert year_row(books, 2028)["label"] == 2028
    assert period_statuses(books, 2028) == ["open"] * 12
    rows = [r for r in _audit(books, card["card_id"]) if r.action == "commit:open_fiscal_year"]
    assert len(rows) == 1
    assert rows[0].actor == "manager"
    assert "open_mode" not in json.loads(rows[0].detail)


@pytest.mark.postgres_only("roles and grants")
def test_manager_approves_close_year_and_closed_by_names_the_manager(books, owner):
    ready_2026(books)
    manager = _manager(books)
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], manager)
    assert posted["kind"] == "posted", posted
    close, created_by = _close_rows(books, 2026)
    assert close["closed_by"] == "manager" and close["closed_at"] is not None
    assert created_by == "manager"
    rows = _audit(books, card["card_id"])
    assert len(rows) == 1
    assert rows[0].actor == "manager"


def test_owner_approving_names_the_owner(books, owner):
    ready_2026(books)
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    close, created_by = _close_rows(books, 2026)
    assert close["closed_by"] == "owner" and close["closed_at"] is not None
    assert created_by == "owner"
    rows = _audit(books, card["card_id"])
    assert len(rows) == 1
    assert rows[0].actor == "owner"


@pytest.mark.postgres_only("roles and grants")
def test_principal_renamed_after_preparing_changes_nothing_for_a_lock(books, owner):
    manager = _manager(books)
    card = door.act(books, "lock_periods", {"through": "2025-12-31"}, owner)
    assert card["kind"] == "card", card
    _rename(books, "manager", "head")
    posted = door.approve(books, card["card_id"], card["digest"], manager)
    assert posted["kind"] == "posted", posted
    assert period_statuses(books, 2025) == ["locked"] * 12
    rows = _audit(books, card["card_id"])
    assert len(rows) == 1
    assert rows[0].actor == "head"


@pytest.mark.postgres_only("roles and grants")
def test_principal_renamed_after_preparing_changes_nothing_for_a_close(books, owner):
    ready_2026(books)
    manager = _manager(books)
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    _rename(books, "manager", "head")
    posted = door.approve(books, card["card_id"], card["digest"], manager)
    assert posted["kind"] == "posted", posted
    close, created_by = _close_rows(books, 2026)
    assert close["closed_by"] == "head" and close["closed_at"] is not None
    assert created_by == "head"
    rows = _audit(books, card["card_id"])
    assert len(rows) == 1
    assert rows[0].actor == "head"


def test_open_mode_audit_row_names_the_owner_with_the_mark(books, owner):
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
