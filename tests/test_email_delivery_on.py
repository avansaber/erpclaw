"""Delivery is on for an approved email card; sending again stays planned.

An approved email card in eval books is delivered to the folder connector,
while resend_message still refuses planned under the release resend switch.
"""
from __future__ import annotations

import os
from email import message_from_binary_file

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, db, door, outbox, plugins, setup
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx

from conftest import RELEASED, drop_everything, empty_books

COMPANY = "Stark Manufacturing"
CUSTOMER = "Acme Corporation"
TO = "ap@acme.example"
ITEM = "Copper Wire"
DAY = "2026-11-15"


def _play(eng, owner, action, fields, monkeypatch, day=DAY):
    """One approved card on the given business day; the tests fail otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _make_eval_books(monkeypatch):
    """Eval books (the eval mark, not the demo mark) with the mail folder
    connector switched on, as the email-ready seed does."""
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    owner = door.person(eng)
    _play(eng, owner, "set_up_company",
          {"name": COMPANY, "currency": "USD", "fiscal_year_start_month": 1,
           "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
          monkeypatch, "2025-01-01")
    _play(eng, owner, "add_customer", {"name": CUSTOMER, "email": TO}, monkeypatch, "2025-01-01")
    _play(eng, owner, "add_item",
          {"name": ITEM, "price": "28.00", "unit": "each", "kind": "service"},
          monkeypatch, "2025-01-01")
    _play(eng, owner, "switch_on_plugin", {"plugin": "email_folder"}, monkeypatch, "2025-01-01")
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    assert door.books_marked(eng) is True
    return eng, owner


def _outbox_rows(eng):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.outbox).order_by(m.outbox.c.created_at)).mappings()]


def _mail_files():
    mail_dir = os.environ["ERPCLAW_MAIL_DIR"]
    return sorted(n for n in os.listdir(mail_dir)) if os.path.isdir(mail_dir) else []


def _mail_to(name):
    with open(os.path.join(os.environ["ERPCLAW_MAIL_DIR"], name), "rb") as handle:
        return message_from_binary_file(handle)["To"]


def test_approved_email_card_is_delivered_in_eval_books_while_resend_stays_planned(monkeypatch):
    assert RELEASED[2][1] == "Core"  # this release keeps sending again planned
    eng, owner = _make_eval_books(monkeypatch)
    try:
        _, posted = _play(eng, owner, "create_invoice",
                           {"customer": CUSTOMER,
                            "items": [{"item": ITEM, "quantity": "2", "rate": "28.00"}]},
                           monkeypatch)
        number = posted["data"]["number"]

        monkeypatch.setenv("ERPCLAW_TODAY", DAY)
        card = door.act(eng, "email_invoice", {"invoice": number}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        assert posted["data"] == {"number": number, "to": TO}
        (queued,) = _outbox_rows(eng)
        assert queued["status"] == "queued"

        # The runner delivers after approval, through the folder connector.
        assert outbox.DELIVERY_PLANNED is None
        results = outbox.deliver_pending(eng)
        assert [r["status"] for r in results] == ["accepted"]
        (row,) = _outbox_rows(eng)
        assert row["status"] == "accepted"
        assert outbox.owner_text(row).startswith("Written to the mail folder at ")
        (name,) = _mail_files()
        assert _mail_to(name) == TO

        # Sending again is not part of sending: under the release resend switch it
        # refuses planned, as today, while delivery still runs.
        monkeypatch.setattr(outbox, "PLANNED", "Core")
        with eng.begin() as conn:
            conn.execute(m.outbox.update().where(m.outbox.c.id == row["id"]).values(status="failed"))
        with pytest.raises(Refusal) as exc:
            approvals.propose(eng, plugins.REGISTRY.contracts["resend_message"], {"message": row["id"]})
        assert exc.value.code == "planned" and exc.value.capability == "planned.messaging"
        refused = door.act(eng, "resend_message", {"message": row["id"]}, owner)
        assert refused["kind"] == "nothing_fits", refused  # the door hides a planned action
        with eng.begin() as conn:
            second = outbox.enqueue(company_ctx(conn), "send_message", TO, "Invoice follow-up",
                                    "A second approved message.", None)
        assert outbox.deliver_pending(eng)[0]["status"] == "accepted"
        with eng.connect() as conn:
            assert dict(conn.execute(select(m.outbox).where(m.outbox.c.id == second)).mappings().one())[
                "status"] == "accepted"
        assert len(_mail_files()) == 2
    finally:
        drop_everything(eng)
        eng.dispose()
