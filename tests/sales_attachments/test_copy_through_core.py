"""The sales plugin copies attachment rows through core, never by writing core's table itself.

A conversion and a recurring run copy the same rows as before (names, types, sizes, sha256,
`copy_to_invoice` false, the operation key), now through `erpclaw_core.attachments.copy_files`;
an unknown voucher type is refused by the core function; a removed source beside a live one
copies only the live file, and the new row's removed columns stay empty.
"""
from __future__ import annotations

import hashlib
import os
from email import policy
from email.parser import BytesParser
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_core import attachments as core_attachments
from erpclaw_core import door, outbox
from erpclaw_core import models as m
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx

from file_samples import PDF, PNG
from conftest import PG_URL

DAY = "2026-11-15"


def _play(eng, owner, action, fields, monkeypatch, day=DAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _hold(eng, name, data, person="owner"):
    with eng.begin() as conn:
        return core_uploads.hold(company_ctx(conn), person, name, data)


def _owner(eng):
    return door.person(eng)


def _invoice_id(eng, number):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        return conn.execute(select(t.invoice.c.id).where(t.invoice.c.number == number)).scalar_one()


def _invoice_key(eng, number):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        return conn.execute(select(t.invoice.c.operation_key).where(
            t.invoice.c.number == number)).scalar_one()


def _kept(eng, voucher_type, voucher_id):
    with eng.connect() as conn:
        return core_attachments.files_for(company_ctx(conn), voucher_type, voucher_id)


def _raw_rows(eng, voucher_type, voucher_id):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.attachment).where(
            m.attachment.c.voucher_type == voucher_type,
            m.attachment.c.voucher_id == voucher_id).order_by(m.attachment.c.name)).mappings()]


def _watch_core_copy(monkeypatch):
    """The core copy calls a card commit makes, with each call's returned rows."""
    calls, orig = [], core_attachments.copy_files

    def wrap(ctx, *, person, rows, to_type, to_id, operation_key):
        out = orig(ctx, person=person, rows=rows, to_type=to_type, to_id=to_id,
                   operation_key=operation_key)
        calls.append({"person": person, "rows": [dict(r) for r in rows], "to_type": to_type,
                      "to_id": to_id, "operation_key": operation_key, "returned": out})
        return out

    monkeypatch.setattr(core_attachments, "copy_files", wrap)
    return calls


def test_conversion_copies_the_marked_file_through_core(engine, monkeypatch):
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
    calls = _watch_core_copy(monkeypatch)
    _, posted = _play(engine, owner, "convert_estimate", {"estimate": number}, monkeypatch)
    inv = posted["data"]["number"]
    inv_id = _invoice_id(engine, inv)
    assert len(calls) == 1
    call = calls[0]
    assert call["to_type"] == "sales_invoice" and call["to_id"] == inv_id
    assert [r["name"] for r in call["rows"]] == ["contract.pdf"]
    assert call["operation_key"] == _invoice_key(engine, inv) is not None
    assert [(r["name"], r["media_type"], r["size"], r["sha256"])
            for r in call["returned"]] == [("contract.pdf", "application/pdf", len(PDF),
                                            hashlib.sha256(PDF).hexdigest())]
    kept = _kept(engine, "sales_invoice", inv_id)
    assert [(f["name"], f["media_type"], f["size"], f["sha256"]) for f in kept] == [
        ("contract.pdf", "application/pdf", len(PDF), hashlib.sha256(PDF).hexdigest())]
    (row,) = _raw_rows(engine, "sales_invoice", inv_id)
    assert row["copy_to_invoice"] is False
    assert row["operation_key"] == _invoice_key(engine, inv) is not None
    assert row["added_by"] == owner["name"]
    assert (row["removed_operation_key"], row["removed_at"], row["removed_by"]) == (None, None, None)


def _schedule(eng, owner, monkeypatch, files):
    _, created = _play(eng, owner, "create_recurring_invoice",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                        "unit": "month", "start_date": "2026-10-01", "email": True,
                        "attach_files": True}, monkeypatch)
    number = created["data"]["number"]
    for name, data in files:
        _hold(eng, name, data)
        _play(eng, owner, "attach_files", {"document": number, "files": [name]}, monkeypatch)
    return number


def _run_key(eng, inv_id):
    from erpclaw_sales import recurring as rec

    with eng.connect() as conn:
        return conn.execute(select(rec.run.c.operation_key).where(
            rec.run.c.invoice_id == inv_id)).scalar_one()


def test_recurring_run_copies_the_schedule_files_through_core(engine, monkeypatch):
    owner = _owner(engine)
    number = _schedule(engine, owner, monkeypatch, [("contract.pdf", PDF), ("site.png", PNG)])
    calls = _watch_core_copy(monkeypatch)
    _, posted = _play(engine, owner, "make_due_invoices", {"schedules": [number]}, monkeypatch)
    inv = posted["data"]["invoices"][0]["invoice"]
    inv_id = _invoice_id(engine, inv)
    assert calls  # one core copy per made invoice
    assert all(c["to_type"] == "sales_invoice"
               and sorted(r["name"] for r in c["rows"]) == ["contract.pdf", "site.png"]
               for c in calls)
    assert {c["operation_key"] for c in calls} == {_run_key(engine, inv_id)} != {None}
    (call,) = [c for c in calls if c["to_id"] == inv_id]
    assert call["operation_key"] == _run_key(engine, inv_id)
    want = {("contract.pdf", "application/pdf", len(PDF), hashlib.sha256(PDF).hexdigest()),
            ("site.png", "image/png", len(PNG), hashlib.sha256(PNG).hexdigest())}
    assert {(r["name"], r["media_type"], r["size"], r["sha256"])
            for r in call["returned"]} == want
    kept = _kept(engine, "sales_invoice", inv_id)
    assert {(f["name"], f["media_type"], f["size"], f["sha256"]) for f in kept} == want
    rows = _raw_rows(engine, "sales_invoice", inv_id)
    assert [r["copy_to_invoice"] for r in rows] == [False, False]
    assert {r["operation_key"] for r in rows} == {_run_key(engine, inv_id)} != {None}
    assert {(r["removed_operation_key"], r["removed_at"], r["removed_by"]) for r in rows} == {(None, None, None)}
    # The returned rows feed the run's mail, as before.
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", PG_URL)
    assert outbox.deliver_pending(engine)[0]["status"] == "accepted"
    with engine.connect() as conn:
        oid = conn.execute(select(m.outbox.c.id).where(
            m.outbox.c.subject.like(f"%{inv}%")).order_by(m.outbox.c.created_at)).scalars().first()
    mail = BytesParser(policy=policy.default).parsebytes(
        Path(os.environ["ERPCLAW_MAIL_DIR"], f"{oid}.eml").read_bytes())
    assert [(p.get_filename(), p.get_content()) for p in mail.iter_attachments()] == [
        ("contract.pdf", PDF), ("site.png", PNG)]


def test_core_copy_files_refuses_an_unknown_voucher_type(engine, monkeypatch):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]},
                       monkeypatch)
    number = created["data"]["number"]
    _hold(engine, "contract.pdf", PDF)
    _play(engine, owner, "attach_files", {"document": number, "files": ["contract.pdf"]}, monkeypatch)
    from erpclaw_core.plugins import call_service

    with engine.connect() as conn:
        est = call_service(company_ctx(conn), "sales", "sales_quotes.get_estimate",
                           {"estimate_id": number})
    rows = _kept(engine, "sales_estimate", est["id"])
    assert len(rows) == 1
    before = len(_raw_rows(engine, "sales_estimate", est["id"]))
    with engine.begin() as conn:
        with pytest.raises(ValueError, match="voucher_type"):
            core_attachments.copy_files(company_ctx(conn), person=owner, rows=rows,
                                        to_type="sales_invoice_draft", to_id=est["id"],
                                        operation_key="never-used")
    assert len(_raw_rows(engine, "sales_estimate", est["id"])) == before


def test_convert_with_a_removed_source_copies_only_the_live_file(engine, monkeypatch):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]},
                       monkeypatch)
    number = created["data"]["number"]
    _hold(engine, "contract.pdf", PDF)
    _play(engine, owner, "attach_files", {"document": number, "files": ["contract.pdf"]}, monkeypatch)
    _hold(engine, "site.png", PNG)
    _play(engine, owner, "attach_files", {"document": number, "files": ["site.png"]}, monkeypatch)
    _play(engine, owner, "remove_attachment", {"document": number, "file": "site.png"}, monkeypatch)
    from erpclaw_core.plugins import call_service

    with engine.connect() as conn:
        est = call_service(company_ctx(conn), "sales", "sales_quotes.get_estimate",
                           {"estimate_id": number})
    sources = _raw_rows(engine, "sales_estimate", est["id"])
    assert sorted(r["name"] for r in sources) == ["contract.pdf", "site.png"]
    gone = [r for r in sources if r["name"] == "site.png"][0]
    assert gone["removed_at"] is not None and gone["removed_operation_key"] is not None
    _, posted = _play(engine, owner, "convert_estimate", {"estimate": number}, monkeypatch)
    inv_id = _invoice_id(engine, posted["data"]["number"])
    kept = _kept(engine, "sales_invoice", inv_id)
    assert [(f["name"], f["sha256"]) for f in kept] == [("contract.pdf", hashlib.sha256(PDF).hexdigest())]
    (row,) = _raw_rows(engine, "sales_invoice", inv_id)
    assert (row["removed_operation_key"], row["removed_at"], row["removed_by"]) == (None, None, None)
