"""A receipt photo on an expense card: read, shown beside the rows, and kept with the expense.

The amount read from a photo comes in its own field and posts only from a card that shows that photo; the held
photo is the preparer's, also when another person approves; the approved commit keeps it with the expense.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sys
from decimal import Decimal

sys.path.insert(0, "tests")

import pytest
from sqlalchemy import select

from bookdiff import changes, snapshot
from conftest import IS_SQLITE_RUN, drop_everything, empty_books
from erpclaw_core.common import new_id, now
from erpclaw_core import administration, db, door, setup
from erpclaw_core import attachments as core_attachments
from erpclaw_core import models as m
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx
from file_samples import JPG_PLAIN, PNG

TODAY = "2026-11-17"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Receipt Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        cash = door.act(eng, "add_cash_account", {}, owner)
        assert cash["kind"] == "card", cash
        assert door.approve(eng, cash["card_id"], cash["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _hold(eng, name, data, person="owner"):
    with eng.begin() as conn:
        return core_uploads.hold(company_ctx(conn), person, name, data)


def _expire(eng, uid):
    with eng.begin() as conn:
        at = dt.datetime.now(dt.timezone.utc)
        conn.execute(m.upload.update().where(m.upload.c.id == uid).values(
            created_at=at - dt.timedelta(hours=25), expires_at=at - dt.timedelta(hours=1)))


def _held(eng, person="owner"):
    with eng.connect() as conn:
        return core_uploads.held(company_ctx(conn), person)


def _clerk(eng):
    with eng.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name="clerk", kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in ("view", "draft"):
                conn.execute(m.principal_grant.insert().values(
                    principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, "clerk", ["view", "draft"], [cid])
    return door.person(eng, "clerk")


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _fields(**more):
    out = {"account": "Office Supplies", "paid_from": "cash", "date": TODAY}
    out.update(more)
    return out


def _expense_id(eng, number):
    from erpclaw_expenses import tables as t

    with eng.connect() as conn:
        return conn.execute(select(t.expense.c.id).where(t.expense.c.number == number)).scalar_one()


def _kept(eng, number):
    with eng.connect() as conn:
        return core_attachments.files_for(company_ctx(conn), "supplier_expense", _expense_id(eng, number))


def _ledger(eng):
    with eng.connect() as conn:
        rows = conn.execute(
            select(m.account.c.number, m.account.c.name, m.ledger_entry.c.debit, m.ledger_entry.c.credit)
            .join(m.account, m.account.c.id == m.ledger_entry.c.account_id)
            .order_by(m.account.c.number)).all()
    return [(n, name, Decimal(d), Decimal(c)) for n, name, d, c in rows]


def _check_photo_card(card, held):
    rows = _rows(card)
    assert rows["Receipt"]["value"] == "receipt.jpg (JPEG)"
    labels = [row["label"] for row in card["rows"]]
    assert labels.index("Receipt") == labels.index("Amount") + 1
    assert card["photo"] == {"name": "receipt.jpg", "media_type": "image/jpeg", "size": held["size"],
                             "sha256": held["sha256"]}
    assert held["id"] not in json.dumps(card)


def _check_posted(eng, posted, held):
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "EXP-2026-00001", "amount": "23.47"}
    assert "The receipt photo receipt.jpg is kept with it." in posted["text"]
    assert _ledger(eng) == [("1110", "Cash on Hand", Decimal("0"), Decimal("23.47")),
                            ("6300", "Office Supplies", Decimal("23.47"), Decimal("0"))]
    kept = _kept(eng, "EXP-2026-00001")
    assert [(f["name"], f["sha256"]) for f in kept] == [("receipt.jpg", held["sha256"])]
    assert _held(eng) == []


def test_a_read_amount_posts_with_its_photo_kept(books):
    eng, owner = books
    held = _hold(eng, "receipt.jpg", JPG_PLAIN)
    card = door.act(eng, "record_expense", _fields(amount_read="23.47", receipt="receipt.jpg"), owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Amount"]["amounts"] == ["23.47"]
    assert rows["Amount"]["value"] == "23.47 USD (read from the photo: check it)"
    _check_photo_card(card, held)
    assert [b["amount"] for b in card["books"]] == ["23.47", "23.47"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    _check_posted(eng, posted, held)


def test_a_typed_amount_with_a_named_photo_keeps_it(books):
    eng, owner = books
    held = _hold(eng, "receipt.jpg", JPG_PLAIN)
    card = door.act(eng, "record_expense", _fields(amount="23.47", receipt="receipt.jpg"), owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Amount"]["value"] == "23.47 USD"
    assert "read from the photo" not in json.dumps(card)
    _check_photo_card(card, held)
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    _check_posted(eng, posted, held)


def test_a_read_amount_needs_its_photo(books):
    eng, owner = books
    cases = [
        (_fields(amount_read="23.47"), "receipt_missing",
         "An amount read from a photo needs that photo on the card. Say which photo it is; nothing was changed."),
        (_fields(amount="23.47", amount_read="23.47"), "bad_amount",
         "Send the amount the person said or the amount read from the photo, not both; nothing was changed."),
        (_fields(), "bad_amount", "Say the amount paid; nothing was changed."),
    ]
    for fields, code, text in cases:
        before = snapshot(eng)
        out = door.act(eng, "record_expense", dict(fields), owner)
        assert out["kind"] == "refusal", out
        assert out["code"] == code, out
        assert text in json.dumps(out), out
        assert changes(before, snapshot(eng)) == {}


def test_the_one_held_photo_is_filled_in(books):
    eng, owner = books
    _hold(eng, "IMG_0412.jpg", JPG_PLAIN)
    card = door.act(eng, "record_expense", _fields(amount_read="23.47"), owner)
    assert card["kind"] == "card", card
    assert {"field": "receipt", "value": "IMG_0412.jpg", "why": "only_one",
            "text": "IMG_0412.jpg: you named no photo, and it is the only one you hold."} in card["filled_in"]
    assert card["photo"]["name"] == "IMG_0412.jpg"

    _hold(eng, "second.png", PNG)
    out = door.act(eng, "record_expense", _fields(amount_read="23.47"), owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "receipt_missing", out
    assert sorted(c["label"] for c in out["choices"]) == ["IMG_0412.jpg", "second.png"]

    typed = door.act(eng, "record_expense", _fields(amount="23.47"), owner)
    assert typed["kind"] == "card", typed
    assert "Receipt" not in _rows(typed)
    assert "photo" not in typed
    assert any(w.startswith("You sent a photo that this card does not keep: IMG_0412.jpg")
               for w in typed["warnings"]), typed["warnings"]


def test_the_preparers_photo_is_kept_when_another_person_approves(books):
    eng, owner = books
    clerk = _clerk(eng)
    mine = _hold(eng, "receipt.jpg", JPG_PLAIN, person="clerk")
    other = _hold(eng, "receipt.jpg", PNG, person="owner")
    assert mine["sha256"] != other["sha256"]
    card = door.act(eng, "record_expense", _fields(amount_read="23.47", receipt="receipt.jpg"), clerk)
    assert card["kind"] == "card", card
    assert card["photo"]["sha256"] == mine["sha256"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    kept = _kept(eng, posted["data"]["number"])
    assert [f["sha256"] for f in kept] == [mine["sha256"]]
    assert _held(eng, "clerk") == []
    assert [u["sha256"] for u in _held(eng, "owner")] == [other["sha256"]]


def test_a_changed_or_expired_photo_posts_nothing(books):
    eng, owner = books
    _hold(eng, "receipt.jpg", JPG_PLAIN)
    card = door.act(eng, "record_expense", _fields(amount_read="23.47", receipt="receipt.jpg"), owner)
    assert card["kind"] == "card", card
    _hold(eng, "receipt.jpg", PNG)
    fresh = door.approve(eng, card["card_id"], card["digest"], owner)
    assert fresh["kind"] == "card", fresh
    assert fresh["photo"]["sha256"] == hashlib.sha256(PNG).hexdigest()
    assert _ledger(eng) == []

    for u in _held(eng):
        _expire(eng, u["id"])
    out = door.approve(eng, fresh["card_id"], fresh["digest"], owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "upload_expired", out
    assert _ledger(eng) == []
    with eng.connect() as conn:
        assert conn.execute(select(m.attachment.c.id).where(
            m.attachment.c.voucher_type == "supplier_expense")).first() is None


def test_the_same_receipt_twice_warns(books):
    eng, owner = books
    _hold(eng, "receipt.jpg", JPG_PLAIN)
    card = door.act(eng, "record_expense", _fields(amount_read="23.47", receipt="receipt.jpg"), owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    _hold(eng, "receipt-again.jpg", JPG_PLAIN)
    again = door.act(eng, "record_expense", _fields(amount_read="23.47", receipt="receipt-again.jpg"), owner)
    assert again["kind"] == "card", again
    assert "The same receipt photo is already kept with EXP-2026-00001." in again["warnings"]
