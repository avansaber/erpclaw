"""A card notes a repeat of a change that posted for the same person in the last 30 minutes."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, update

from erpclaw_core import administration, approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import new_id, now
from conftest import IS_SQLITE_RUN
import pytest


def _owner(engine):
    return door.person(engine)


def _second(engine, name="amina", permissions=("view", "draft", "approve", "post")):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name=name, kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in permissions:
                conn.execute(m.principal_grant.insert().values(
                    principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, name, list(permissions), [cid])
    return door.person(engine, name)


def _backdate_posted(engine, card_id: str, minutes: int):
    when = now() - timedelta(minutes=minutes)
    with engine.begin() as conn:
        key = conn.execute(select(m.approval.c.operation_key).where(
            m.approval.c.id == card_id)).scalar_one()
        conn.execute(update(m.operation_outcome).where(
            m.operation_outcome.c.approval_id == card_id).values(committed_at=when))
    return when


def _repeat_notes(card: dict) -> list[str]:
    return [w for w in card.get("warnings", []) if "was posted" in w]


def _post(engine, owner, action: str, fields: dict):
    card = door.act(engine, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def test_repeat_with_other_spelling_and_explicit_default_date_gets_note(engine):
    owner = _owner(engine)
    first = door.act(engine, "record_payment",
                     {"customer": "hooli", "amount": "10.00"}, owner)
    assert first["kind"] == "card", first
    posted = door.approve(engine, first["card_id"], first["digest"], owner)
    assert posted["kind"] == "posted", posted
    number = posted["data"]["number"]
    _backdate_posted(engine, first["card_id"], 3)
    second = door.act(engine, "record_payment",
                      {"customer": "Hooli", "amount": "10.00", "date": "2026-10-26"}, owner)
    assert second["kind"] == "card", second
    notes = _repeat_notes(second)
    assert len(notes) == 1, second["warnings"]
    assert number in notes[0] and "3 minutes ago" in notes[0], notes[0]


def test_different_quantity_gets_no_note(engine):
    owner = _owner(engine)
    first = door.act(engine, "create_invoice",
                     {"customer": "Acme Corporation",
                      "items": [{"item": "Copper Wire", "quantity": "2"}]}, owner)
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    second = door.act(engine, "create_invoice",
                      {"customer": "Acme Corporation",
                       "items": [{"item": "Copper Wire", "quantity": "3"}]}, owner)
    assert second["kind"] == "card", second
    assert _repeat_notes(second) == [], second["warnings"]


def test_repeat_by_another_person_gets_no_note(engine):
    owner = _owner(engine)
    other = _second(engine)
    first = door.act(engine, "create_invoice",
                     {"customer": "Acme Corporation",
                      "items": [{"item": "Copper Wire", "quantity": "2"}]}, owner)
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    second = door.act(engine, "create_invoice",
                      {"customer": "Acme Corporation",
                       "items": [{"item": "Copper Wire", "quantity": "2"}]}, other)
    assert second["kind"] == "card", second
    assert _repeat_notes(second) == [], second["warnings"]


def test_declined_or_expired_first_card_gets_no_note(engine):
    owner = _owner(engine)
    fields = {"customer": "Acme Corporation",
              "items": [{"item": "Copper Wire", "quantity": "2"}]}
    declined = door.act(engine, "create_invoice", dict(fields), owner)
    assert door.decline(engine, declined["card_id"], owner)["kind"] == "declined"
    again = door.act(engine, "create_invoice", dict(fields), owner)
    assert again["kind"] == "card", again
    assert _repeat_notes(again) == [], again["warnings"]

    expiring = door.act(engine, "create_invoice",
                        {"customer": "Hooli",
                         "items": [{"item": "Copper Wire", "quantity": "2"}]}, owner)
    with engine.begin() as conn:
        conn.execute(update(m.approval).where(
            m.approval.c.id == expiring["card_id"]).values(
            expires_at=now() - timedelta(minutes=1)))
    after = door.act(engine, "create_invoice",
                     {"customer": "Hooli",
                      "items": [{"item": "Copper Wire", "quantity": "2"}]}, owner)
    assert after["kind"] == "card", after
    assert _repeat_notes(after) == [], after["warnings"]


def test_repeat_after_31_minutes_gets_no_note(engine):
    owner = _owner(engine)
    fields = {"customer": "Acme Corporation",
              "items": [{"item": "Copper Wire", "quantity": "2"}]}
    first = door.act(engine, "create_invoice", dict(fields), owner)
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    _backdate_posted(engine, first["card_id"], 31)
    second = door.act(engine, "create_invoice", dict(fields), owner)
    assert second["kind"] == "card", second
    assert _repeat_notes(second) == [], second["warnings"]


def test_repeat_note_is_inside_the_digest(engine):
    import json

    owner = _owner(engine)
    fields = {"customer": "Acme Corporation",
              "items": [{"item": "Copper Wire", "quantity": "2"}]}
    first = door.act(engine, "create_invoice", dict(fields), owner)
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    second = door.act(engine, "create_invoice", dict(fields), owner)
    assert second["kind"] == "card", second
    assert _repeat_notes(second) != [], second["warnings"]
    with engine.connect() as conn:
        row = dict(conn.execute(select(m.approval).where(
            m.approval.c.id == second["card_id"])).mappings().one())
    args = json.loads(row["args_json"])
    read_set = json.loads(row["read_set_json"])
    preview = json.loads(row["card_json"])
    assert any("was posted" in w for w in preview["warnings"])
    card = {key: row[key] for key in (
        "id", "principal_id", "company_id", "conversation_id", "contract",
        "contract_version", "policy_version", "impl_version", "nonce",
        "operation_key", "expires_at")}
    assert approvals.digest(approvals._fields(card, args, read_set, preview)) == row["digest"]
    changed = dict(preview)
    changed["warnings"] = [w + "!" if "was posted" in w else w for w in preview["warnings"]]
    assert approvals.digest(approvals._fields(card, args, read_set, changed)) != row["digest"]


def test_second_card_approved_after_first_posts(engine):
    """Two identical cards proposed before either posts: both approve, no spurious fresh card."""
    owner = _owner(engine)
    fields = {"customer": "Acme Corporation",
              "items": [{"item": "Copper Wire", "quantity": "2"}]}
    first = door.act(engine, "create_invoice", dict(fields), owner)
    second = door.act(engine, "create_invoice", dict(fields), owner)
    assert first["kind"] == "card" and second["kind"] == "card"
    assert _repeat_notes(first) == [] and _repeat_notes(second) == []
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    approved = door.approve(engine, second["card_id"], second["digest"], owner)
    assert approved["kind"] == "posted", approved


def test_repeat_card_with_note_approves_and_posts(engine):
    """A repeat proposed after the first posted carries the note and still posts: a note,
    not a refusal, and the owner decides."""
    owner = _owner(engine)
    fields = {"customer": "Acme Corporation",
              "items": [{"item": "Copper Wire", "quantity": "2"}]}
    first = door.act(engine, "create_invoice", dict(fields), owner)
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    second = door.act(engine, "create_invoice", dict(fields), owner)
    assert second["kind"] == "card", second
    assert len(_repeat_notes(second)) == 1, second["warnings"]
    approved = door.approve(engine, second["card_id"], second["digest"], owner)
    assert approved["kind"] == "posted", approved


def test_repeat_note_does_not_drift_between_propose_and_approve(engine):
    """Approval carries the shown note: even when "how long ago" moved on, the card posts."""
    owner = _owner(engine)
    fields = {"customer": "Acme Corporation",
              "items": [{"item": "Copper Wire", "quantity": "2"}]}
    first = door.act(engine, "create_invoice", dict(fields), owner)
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    _backdate_posted(engine, first["card_id"], 3)
    second = door.act(engine, "create_invoice", dict(fields), owner)
    assert "3 minutes ago" in _repeat_notes(second)[0]
    _backdate_posted(engine, first["card_id"], 5)
    approved = door.approve(engine, second["card_id"], second["digest"], owner)
    assert approved["kind"] == "posted", approved


def test_pay_supplier_repeat_has_note_naming_first_payment_and_posts(engine):
    """Without the first test's skip: the second pay carries the repeat note naming SPAY-2026-00001,
    and still posts as the shown wording is carried over in the pay_supplier recheck."""
    owner = _owner(engine)
    _post(engine, owner, "add_supplier", {"name": "Steel Co"})
    _post(engine, owner, "record_bill",
          {"supplier": "Steel Co", "lines": [{"account": "Electricity", "amount": "2000.00"}],
           "date": "2026-10-20", "due_date": "2026-11-20", "submit": True})
    fields = {"supplier": "Steel Co", "amount": "920.00"}
    first = door.act(engine, "pay_supplier", dict(fields), owner)
    assert first["kind"] == "card", first
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    second = door.act(engine, "pay_supplier", dict(fields), owner)
    assert second["kind"] == "card", second
    notes = _repeat_notes(second)
    assert len(notes) == 1, second["warnings"]
    assert "SPAY-2026-00001" in notes[0], notes[0]
    approved = door.approve(engine, second["card_id"], second["digest"], owner)
    assert approved["kind"] == "posted", approved
