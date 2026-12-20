"""Files that follow a conversion, and files on a recurring schedule.

A quote's files marked to follow move onto its invoice on conversion; a schedule's files move onto each made
invoice and, when the run is emailed, into its mail, refused on the card over 10 MB together.
"""
from __future__ import annotations

import hashlib
import os
from email import policy
from email.parser import BytesParser
from pathlib import Path

from sqlalchemy import select

from erpclaw_core import door, outbox
from erpclaw_core import models as m
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx

from file_samples import PDF, PNG
from conftest import PG_URL

MI = 1024 * 1024
DAY = "2026-11-15"


def _play(eng, owner, action, fields, monkeypatch, day=DAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refuse(eng, owner, action, fields, monkeypatch, day=DAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "refusal", out
    return out


def _hold(eng, name, data, person="owner"):
    with eng.begin() as conn:
        return core_uploads.hold(company_ctx(conn), person, name, data)


def _owner(eng):
    return door.person(eng)


def _rows(card):
    return [(r["label"], r["value"]) for r in card["rows"]]


def _files_of(eng, voucher_type, number, id_by_number):
    from erpclaw_core import attachments as core_attachments

    with eng.connect() as conn:
        return core_attachments.files_for(company_ctx(conn), voucher_type, id_by_number(eng, number))


def _invoice_id(eng, number):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        return conn.execute(select(t.invoice.c.id).where(t.invoice.c.number == number)).scalar_one()


def _deliver(eng, monkeypatch):
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", PG_URL)
    return outbox.deliver_pending(eng)


def _mail_of(eng, number):
    with eng.connect() as conn:
        oid = conn.execute(select(m.outbox.c.id).where(
            m.outbox.c.subject.like(f"%{number}%")).order_by(m.outbox.c.created_at)).scalars().first()
    raw = Path(os.environ["ERPCLAW_MAIL_DIR"], f"{oid}.eml").read_bytes()
    return BytesParser(policy=policy.default).parsebytes(raw)


def _big(kind: bytes, size: int, tag: int) -> bytes:
    assert size <= 10 * MI
    pad = size - len(kind) - 1
    return kind + bytes((tag,)) + b"\0" * pad


def test_convert_lists_and_follows_only_the_marked_files(engine, monkeypatch):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]},
                       monkeypatch)
    number = created["data"]["number"]
    _hold(engine, "contract.pdf", PDF)
    _play(engine, owner, "attach_files", {"document": number, "files": ["contract.pdf"]}, monkeypatch)
    _hold(engine, "draft-notes.png", PNG)
    _play(engine, owner, "attach_files",
          {"document": number, "files": ["draft-notes.png"], "copy_to_invoice": False}, monkeypatch)
    card, posted = _play(engine, owner, "convert_estimate", {"estimate": number}, monkeypatch)
    follows = [v for lb, v in _rows(card) if lb == "File follows"]
    assert follows == [f"contract.pdf ({len(PDF)} bytes, PDF)"]
    inv = posted["data"]["number"]
    kept = _files_of(engine, "sales_invoice", inv, _invoice_id)
    assert [(f["name"], f["sha256"]) for f in kept] == [("contract.pdf", hashlib.sha256(PDF).hexdigest())]
    read = door.act(engine, "list_attachments", {"document": inv}, owner)
    assert read["data"]["count"] == 1
    read = door.act(engine, "list_attachments", {"document": number}, owner)
    assert sorted(f["name"] for f in read["data"]["files"]) == ["contract.pdf", "draft-notes.png"]


def test_convert_without_files_has_no_file_rows(engine, monkeypatch):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]},
                       monkeypatch)
    card, _ = _play(engine, owner, "convert_estimate", {"estimate": created["data"]["number"]},
                    monkeypatch)
    assert [lb for lb, _ in _rows(card) if lb == "File follows"] == []


def _schedule(eng, owner, monkeypatch, files=None, email=True, attach=True):
    _, created = _play(eng, owner, "create_recurring_invoice",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                        "unit": "month", "start_date": "2026-10-01", "email": email,
                        "attach_files": attach}, monkeypatch)
    number = created["data"]["number"]
    for name, data in (files or []):
        _hold(eng, name, data)
        _play(eng, owner, "attach_files", {"document": number, "files": [name]}, monkeypatch)
    return number


def test_recurring_run_copies_the_schedule_files_and_mails_them(engine, monkeypatch):
    owner = _owner(engine)
    number = _schedule(engine, owner, monkeypatch, [("contract.pdf", PDF), ("site.png", PNG)])
    card, posted = _play(engine, owner, "make_due_invoices", {"schedules": [number]}, monkeypatch)
    head = [v for lb, v in _rows(card) if lb == "Invoice"][0]
    assert f"2 files, {len(PDF) + len(PNG)} bytes together" in head
    inv = posted["data"]["invoices"][0]["invoice"]
    kept = _files_of(engine, "sales_invoice", inv, _invoice_id)
    assert sorted(f["name"] for f in kept) == ["contract.pdf", "site.png"]
    assert _deliver(engine, monkeypatch)[0]["status"] == "accepted"
    mail = _mail_of(engine, inv)
    found = [(p.get_filename(), p.get_content()) for p in mail.iter_attachments()]
    assert [(n, b) for n, b in found] == [("contract.pdf", PDF), ("site.png", PNG)]


def test_recurring_run_without_email_still_copies_the_files(engine, monkeypatch):
    owner = _owner(engine)
    number = _schedule(engine, owner, monkeypatch, [("contract.pdf", PDF)], email=False)
    card, posted = _play(engine, owner, "make_due_invoices", {"schedules": [number]}, monkeypatch)
    head = [v for lb, v in _rows(card) if lb == "Invoice"][0]
    assert f"1 file, {len(PDF)} bytes" in head
    inv = posted["data"]["invoices"][0]["invoice"]
    assert len(_files_of(engine, "sales_invoice", inv, _invoice_id)) == 1
    with engine.connect() as conn:
        mails = conn.execute(select(m.outbox.c.id)).all()
    assert mails == []


def test_recurring_run_with_the_flag_off_ignores_the_schedule_files(engine, monkeypatch):
    owner = _owner(engine)
    number = _schedule(engine, owner, monkeypatch, [("contract.pdf", PDF)], attach=False)
    card, posted = _play(engine, owner, "make_due_invoices", {"schedules": [number]}, monkeypatch)
    head = [v for lb, v in _rows(card) if lb == "Invoice"][0]
    assert head.endswith(", no files")
    inv = posted["data"]["invoices"][0]["invoice"]
    assert _files_of(engine, "sales_invoice", inv, _invoice_id) == []
    assert _deliver(engine, monkeypatch)[0]["status"] == "accepted"
    assert not _mail_of(engine, inv).is_multipart()


def test_recurring_mail_over_10_mb_is_refused_at_the_card(engine, monkeypatch):
    owner = _owner(engine)
    number = _schedule(engine, owner, monkeypatch,
                       [("big-six.pdf", _big(PDF, 6 * MI, 11)), ("big-five.png", _big(PNG, 5 * MI, 12))])
    refused = _refuse(engine, owner, "make_due_invoices", {"schedules": [number]}, monkeypatch)
    assert refused["code"] == "attachments_too_large"
    assert f"Schedule {number} run 0" in refused["text"]
    assert "big-six.pdf (6 MB)" in refused["text"] and "big-five.png (5 MB)" in refused["text"]
    with engine.connect() as conn:
        from erpclaw_sales import recurring as rec

        rid = conn.execute(select(rec.recurring.c.id).where(
            rec.recurring.c.number == number)).scalar_one()
        assert conn.execute(select(rec.run).where(rec.run.c.recurring_id == rid)).all() == []


def test_recurring_mail_of_exactly_10_mb_gives_a_card(engine, monkeypatch):
    owner = _owner(engine)
    number = _schedule(engine, owner, monkeypatch,
                       [("five-a.pdf", _big(PDF, 5 * MI, 13)), ("five-b.png", _big(PNG, 5 * MI, 14))])
    card, posted = _play(engine, owner, "make_due_invoices", {"schedules": [number]}, monkeypatch)
    head = [v for lb, v in _rows(card) if lb == "Invoice"][0]
    assert "2 files, 10 MB together" in head
    inv = posted["data"]["invoices"][0]["invoice"]
    assert len(_files_of(engine, "sales_invoice", inv, _invoice_id)) == 2


def test_recurring_run_without_files_keeps_its_card_lines(engine, monkeypatch):
    owner = _owner(engine)
    number = _schedule(engine, owner, monkeypatch)
    card, _ = _play(engine, owner, "make_due_invoices", {"schedules": [number]}, monkeypatch)
    head = [v for lb, v in _rows(card) if lb == "Invoice"][0]
    assert head.endswith(", attach files: yes")
