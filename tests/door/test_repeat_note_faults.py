"""A long repeat note never blocks approval; a lookup error keeps the shown note; the payment rechecks log their errors."""
from __future__ import annotations

import json
import logging
import types
from unittest import mock

from sqlalchemy import select, update

import erpclaw_core
from erpclaw_core import approvals, door, repeat_note
from erpclaw_core import models as m


def _owner(engine):
    return door.person(engine)


def _post(engine, owner, action: str, fields: dict, conversation_id=None):
    card = door.act(engine, action, dict(fields), owner, conversation_id)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _repeat_notes(card: dict) -> list[str]:
    return [w for w in card.get("warnings", []) if "was posted" in w]


def _invoice_fields() -> dict:
    return {"customer": "Acme Corporation",
            "items": [{"item": "Copper Wire", "quantity": "2"}]}


def _store_extra_warning(engine, card_id: str, warning: str) -> str:
    """Append a warning to a pending card's stored preview and re-sign its
    digest; returns the new digest the approval must send."""
    with engine.connect() as conn:
        row = dict(conn.execute(select(m.approval).where(
            m.approval.c.id == card_id)).mappings().one())
    args = json.loads(row["args_json"])
    read_set = json.loads(row["read_set_json"])
    preview = json.loads(row["card_json"])
    preview["warnings"] = [*preview.get("warnings", []), warning]
    card = {key: row[key] for key in (
        "id", "principal_id", "company_id", "conversation_id", "contract",
        "contract_version", "policy_version", "impl_version", "nonce",
        "operation_key", "expires_at")}
    digest = approvals.digest(approvals._fields(card, args, read_set, preview))
    with engine.begin() as conn:
        conn.execute(update(m.approval).where(m.approval.c.id == card_id).values(
            card_json=json.dumps(preview), digest=digest))
    return digest


def _raising_repeat_note(message: str):
    """A stand-in for the late-bound repeat_note module whose note check
    fails: only the payment rechecks bind it late, so only they see this."""
    def _boom(warning):
        raise RuntimeError(message)

    return types.SimpleNamespace(is_repeat_note=_boom)


def test_long_note_card_approves_and_posts(engine):
    owner = _owner(engine)
    fields = _invoice_fields()
    first = door.act(engine, "create_invoice", dict(fields), owner)
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    with mock.patch.object(repeat_note, "ago_text", lambda *args, **kwargs: "L" * 400):
        second = door.act(engine, "create_invoice", dict(fields), owner)
    assert second["kind"] == "card", second
    notes = _repeat_notes(second)
    assert len(notes) == 1, second["warnings"]
    assert len(notes[0]) >= 300 and notes[0].endswith("..."), notes[0]
    assert repeat_note.repeat_number(notes[0]) is None
    approved = door.approve(engine, second["card_id"], second["digest"], owner)
    assert approved["kind"] == "posted", approved


def test_lookup_error_keeps_shown_note_and_logs(engine, caplog):
    owner = _owner(engine)
    _post(engine, owner, "create_invoice", _invoice_fields())
    second = door.act(engine, "create_invoice", _invoice_fields(), owner)
    assert second["kind"] == "card", second
    shown = _repeat_notes(second)
    assert len(shown) == 1, second["warnings"]

    def _raise(*args, **kwargs):
        raise RuntimeError("planted-lookup-boom")

    with caplog.at_level(logging.WARNING, logger="erpclaw_core.repeat_note"):
        with mock.patch.object(repeat_note, "_normalize", _raise):
            approved = door.approve(engine, second["card_id"], second["digest"], owner)
    assert approved["kind"] == "posted", approved
    matching = [r for r in caplog.records if "planted-lookup-boom" in r.getMessage()]
    assert len(matching) == 1, caplog.text
    assert "RuntimeError" in matching[0].getMessage()
    assert "Acme" not in matching[0].getMessage()
    assert "Copper" not in matching[0].getMessage()
    with engine.connect() as conn:
        stored = json.loads(conn.execute(select(m.approval.c.card_json).where(
            m.approval.c.id == second["card_id"])).scalar_one())
    assert shown[0] in stored["warnings"]


def test_pay_supplier_recheck_logs_carryover_error_and_refuses_as_changed(engine, caplog):
    owner = _owner(engine)
    _post(engine, owner, "add_supplier", {"name": "Steel Co"})
    for _ in range(2):
        _post(engine, owner, "record_bill",
              {"supplier": "Steel Co", "lines": [{"account": "Electricity", "amount": "500.00"}],
               "date": "2026-10-20", "due_date": "2026-11-20", "submit": True})
    fields = {"supplier": "Steel Co", "amount": "500.00"}
    first = door.act(engine, "pay_supplier", dict(fields), owner)
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    second = door.act(engine, "pay_supplier", dict(fields), owner)
    assert second["kind"] == "card", second
    assert len(_repeat_notes(second)) == 1, second["warnings"]
    real = erpclaw_core.repeat_note
    proxy = _raising_repeat_note("planted-pay-recheck-boom")
    with caplog.at_level(logging.WARNING, logger="erpclaw_core.supplier_payments"):
        with mock.patch.object(erpclaw_core, "repeat_note", proxy):
            assert approvals.repeat_note is real
            refused = door.approve(engine, second["card_id"], second["digest"], owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "stale", refused
    assert "changed" in refused["text"], refused["text"]
    matching = [r for r in caplog.records if "planted-pay-recheck-boom" in r.getMessage()]
    assert len(matching) == 1, caplog.text
    assert "RuntimeError" in matching[0].getMessage()


def test_reversal_recheck_logs_carryover_error_and_refuses_as_changed(engine, caplog):
    owner = _owner(engine)
    _post(engine, owner, "add_supplier", {"name": "Steel Co"})
    _post(engine, owner, "record_bill",
          {"supplier": "Steel Co", "lines": [{"account": "Electricity", "amount": "500.00"}],
           "date": "2026-10-20", "due_date": "2026-11-20", "submit": True})
    paid = _post(engine, owner, "pay_supplier", {"supplier": "Steel Co", "amount": "500.00"})
    rev = door.act(engine, "reverse_supplier_payment",
                   {"payment": paid["data"]["number"], "date": "2026-10-26",
                    "reason": "paid twice by mistake"}, owner)
    assert rev["kind"] == "card", rev
    assert _repeat_notes(rev) == [], rev["warnings"]
    # A reversal card with a note cannot arise through the door: an identical
    # reversal posted means the payment is already reversed, so the card is
    # refused at proposal. Store a generic note (no readable number) instead.
    note = "The same reverse supplier payment was posted just now."
    assert repeat_note.is_repeat_note(note) and repeat_note.repeat_number(note) is None
    digest = _store_extra_warning(engine, rev["card_id"], note)
    real = erpclaw_core.repeat_note
    proxy = _raising_repeat_note("planted-reversal-recheck-boom")
    with caplog.at_level(logging.WARNING, logger="erpclaw_core.supplier_payment_reversals"):
        with mock.patch.object(erpclaw_core, "repeat_note", proxy):
            assert approvals.repeat_note is real
            refused = door.approve(engine, rev["card_id"], digest, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "stale", refused
    assert "changed" in refused["text"], refused["text"]
    matching = [r for r in caplog.records if "planted-reversal-recheck-boom" in r.getMessage()]
    assert len(matching) == 1, caplog.text
    assert "RuntimeError" in matching[0].getMessage()
