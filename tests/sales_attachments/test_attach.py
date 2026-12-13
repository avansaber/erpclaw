"""Attach, remove and list files on sales documents, through the door.

Held uploads become a document's files on an approved card; the card lists each file, and refusals name the
held or kept names as choices. A removed file stays in mails already sent.
"""
from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import select

from erpclaw_core import attachments as core_attachments
from erpclaw_core import door
from erpclaw_core import files as core_files
from erpclaw_core import models as m
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx

from file_samples import JPG_PLAIN, PDF, PNG


def _play(eng, owner, action, fields):
    """One approved card; the tests fail otherwise."""
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refuse(eng, owner, action, fields):
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


def _hold(eng, name, data, person="owner"):
    with eng.begin() as conn:
        return core_uploads.hold(company_ctx(conn), person, name, data)


def _expire(eng, uid):
    with eng.begin() as conn:
        at = dt.datetime.now(dt.timezone.utc)
        conn.execute(m.upload.update().where(m.upload.c.id == uid).values(
            created_at=at - dt.timedelta(hours=25), expires_at=at - dt.timedelta(hours=1)))


def _invoice(eng, status=("submitted", "partly_paid", "paid")):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.status.in_(status)).order_by(t.invoice.c.number).limit(1)).mappings().one())


def _owner(eng):
    return door.person(eng)


def _rows(card):
    return [(r["label"], r["value"]) for r in card["rows"]]


def test_attach_two_files_lists_each_on_the_card_and_lists_them(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    _hold(engine, "contract.pdf", PDF)
    _hold(engine, "site.png", PNG)
    card, posted = _play(engine, owner, "attach_files", {"document": inv["number"]})
    assert card["rows"][0] == {"label": "Company", "value": "Stark Manufacturing", "amounts": []}
    assert ("Document", f"Invoice {inv['number']}") in _rows(card)
    assert ("File", f"contract.pdf ({len(PDF)} bytes, PDF)") in _rows(card)
    assert ("File", f"site.png ({len(PNG)} bytes, PNG)") in _rows(card)
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    assert posted["data"] == {"number": inv["number"], "files": ["contract.pdf", "site.png"]}
    assert posted["text"].startswith(f"Attached 2 files to invoice {inv['number']}: ")
    # the same card again: the stored outcome, nothing written twice
    again = door.approve(engine, card["card_id"], card["digest"], owner)
    assert again["kind"] == "posted" and again["data"] == posted["data"]
    read = door.act(engine, "list_attachments", {"document": inv["number"]}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["count"] == 2
    names = [f["name"] for f in read["data"]["files"]]
    assert names == ["contract.pdf", "site.png"]
    first = read["data"]["files"][0]
    assert (first["media_type"], first["size"], first["added_by"]) == ("application/pdf", len(PDF), "owner")
    assert first["mails"] == []
    assert "contract.pdf" in read["text"] and "attached by owner" in read["text"]
    # the uploads are consumed: nothing is held anymore
    with engine.connect() as conn:
        assert core_uploads.held(company_ctx(conn), "owner") == []


def test_attach_by_names_picks_only_those(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    _hold(engine, "contract.pdf", PDF)
    _hold(engine, "site.png", PNG)
    _hold(engine, "photo.jpg", JPG_PLAIN)
    card, posted = _play(engine, owner, "attach_files",
                         {"document": inv["number"], "files": ["site.png"]})
    assert [v for lb, v in _rows(card) if lb == "File"] == [f"site.png ({len(PNG)} bytes, PNG)"]
    assert posted["data"]["files"] == ["site.png"]
    with engine.connect() as conn:
        held = sorted(u["name"] for u in core_uploads.held(company_ctx(conn), "owner"))
    assert held == ["contract.pdf", "photo.jpg"]


def test_attach_finds_the_document_by_its_tail(engine):
    from erpclaw_sales import tables as t

    owner = _owner(engine)
    with engine.connect() as conn:
        numbers = sorted(r["number"] for r in conn.execute(select(t.invoice.c.number)).mappings())
    tails: dict[str, list[str]] = {}
    for number in numbers:
        tails.setdefault(str(int(number.rsplit("-", 1)[-1])), []).append(number)
    tail = next(t for t, found in sorted(tails.items()) if len(found) == 1)
    _hold(engine, "contract.pdf", PDF)
    _, posted = _play(engine, owner, "attach_files", {"document": tail})
    assert posted["data"] == {"number": tails[tail][0], "files": ["contract.pdf"]}


def test_attach_unknown_name_refuses_with_the_held_names_as_choices(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    _hold(engine, "contract.pdf", PDF)
    refused = _refuse(engine, owner, "attach_files",
                      {"document": inv["number"], "files": ["missing.pdf"]})
    assert refused["code"] == "upload_unknown"
    assert refused["field"] == "files"
    assert refused["choices"] == [{"label": "contract.pdf",
                                   "fields": {"document": inv["number"], "files": ["contract.pdf"]}}]


def test_attach_with_nothing_held_refuses(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    refused = _refuse(engine, owner, "attach_files", {"document": inv["number"]})
    assert (refused["code"], refused["choices"]) == ("upload_unknown", [])


def test_attach_expired_upload_refuses_expired(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    row = _hold(engine, "contract.pdf", PDF)
    _expire(engine, row["id"])
    refused = _refuse(engine, owner, "attach_files",
                      {"document": inv["number"], "files": ["contract.pdf"]})
    assert refused["code"] == "upload_expired"
    refused = _refuse(engine, owner, "attach_files", {"document": inv["number"]})
    assert refused["code"] == "upload_expired"


def test_attach_without_names_takes_five_and_warns_about_the_rest(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    for n in range(6):
        _hold(engine, f"file-{n}.pdf", PDF + bytes((n,)))
    card, posted = _play(engine, owner, "attach_files", {"document": inv["number"]})
    assert len([1 for lb, _ in _rows(card) if lb == "File"]) == 5
    assert len(posted["data"]["files"]) == 5
    assert any("another card" in w for w in card["warnings"])
    with engine.connect() as conn:
        held = core_uploads.held(company_ctx(conn), "owner")
    assert len(held) == 1


def test_attach_eleventh_file_is_refused(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    for n in range(11):
        _hold(engine, f"file-{n}.pdf", PDF + bytes((n,)))
    for batch in (range(5), range(5, 10)):
        names = [f"file-{n}.pdf" for n in batch]
        _play(engine, owner, "attach_files", {"document": inv["number"], "files": names})
    refused = _refuse(engine, owner, "attach_files",
                      {"document": inv["number"], "files": ["file-10.pdf"]})
    assert refused["code"] == "too_many_files"


def test_attach_same_file_twice_is_refused(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    _hold(engine, "contract.pdf", PDF)
    _play(engine, owner, "attach_files", {"document": inv["number"], "files": ["contract.pdf"]})
    _hold(engine, "contract.pdf", PDF)
    refused = _refuse(engine, owner, "attach_files",
                      {"document": inv["number"], "files": ["contract.pdf"]})
    assert refused["code"] == "already_attached"


def test_attach_same_bytes_twice_on_one_card_is_refused(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    _hold(engine, "contract.pdf", PDF)
    _hold(engine, "contract-copy.pdf", PDF)
    refused = _refuse(engine, owner, "attach_files", {"document": inv["number"]})
    assert refused["code"] == "already_attached"


def test_same_file_on_two_documents_shares_its_bytes(engine):
    from erpclaw_sales import tables as t

    owner = _owner(engine)
    with engine.connect() as conn:
        numbers = [r["number"] for r in conn.execute(select(t.invoice.c.number).where(
            t.invoice.c.status == "submitted").order_by(t.invoice.c.number).limit(2)).mappings()]
    assert len(numbers) == 2
    _hold(engine, "contract.pdf", PDF)
    _play(engine, owner, "attach_files", {"document": numbers[0]})
    _hold(engine, "contract.pdf", PDF)
    _play(engine, owner, "attach_files", {"document": numbers[1]})
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        first = core_attachments.files_for(ctx, "sales_invoice", _invoice_id(engine, numbers[0]))
        second = core_attachments.files_for(ctx, "sales_invoice", _invoice_id(engine, numbers[1]))
        assert len(first) == len(second) == 1
        assert first[0]["file_id"] != second[0]["file_id"]
        assert first[0]["sha256"] == second[0]["sha256"]
        one = core_files.row(ctx, first[0]["file_id"])
        two = core_files.row(ctx, second[0]["file_id"])
        assert (one["sha256"], one["size"]) == (two["sha256"], two["size"])
        assert core_files.file_path(core_files.root_dir(conn), ctx.company_id,
                                    one["sha256"]).read_bytes() == PDF


def _invoice_id(engine, number):
    from erpclaw_sales import tables as t

    with engine.connect() as conn:
        return conn.execute(select(t.invoice.c.id).where(t.invoice.c.number == number)).scalar_one()


def test_remove_attachment_hides_it_and_names_the_kept_files(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    _hold(engine, "contract.pdf", PDF)
    _hold(engine, "site.png", PNG)
    _play(engine, owner, "attach_files", {"document": inv["number"]})
    card, posted = _play(engine, owner, "remove_attachment",
                         {"document": inv["number"], "file": "contract.pdf"})
    assert ("File", f"contract.pdf ({len(PDF)} bytes, PDF)") in _rows(card)
    assert ("Sent mails", "Mails already sent keep their copy.") in _rows(card)
    assert posted["data"] == {"number": inv["number"], "file": "contract.pdf"}
    read = door.act(engine, "list_attachments", {"document": inv["number"]}, owner)
    assert [f["name"] for f in read["data"]["files"]] == ["site.png"]
    refused = _refuse(engine, owner, "remove_attachment",
                      {"document": inv["number"], "file": "contract.pdf"})
    assert refused["code"] == "attachment_unknown"
    assert refused["choices"] == [{"label": "site.png",
                                   "fields": {"document": inv["number"], "file": "site.png"}}]


def test_attach_to_cancelled_invoice_is_refused_but_its_files_stay_readable(engine):
    owner = _owner(engine)
    inv = _invoice(engine, status=("cancelled",))
    _hold(engine, "contract.pdf", PDF)
    refused = _refuse(engine, owner, "attach_files", {"document": inv["number"]})
    assert refused["code"] == "document_cancelled"
    read = door.act(engine, "list_attachments", {"document": inv["number"]}, owner)
    assert read["kind"] == "read" and read["data"]["count"] == 0


def test_attach_to_lost_quote_is_refused(engine):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    number = created["data"]["number"]
    _play(engine, owner, "change_estimate", {"estimate": number, "status": "lost"})
    _hold(engine, "contract.pdf", PDF)
    refused = _refuse(engine, owner, "attach_files", {"document": number})
    assert refused["code"] == "document_cancelled"


def test_attach_to_draft_invoice_is_allowed(engine):
    owner = _owner(engine)
    inv = _invoice(engine, status=("draft",))
    _hold(engine, "contract.pdf", PDF)
    _, posted = _play(engine, owner, "attach_files", {"document": inv["number"]})
    assert posted["data"]["number"] == inv["number"]


def test_attach_to_schedule_and_list_it(engine):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_recurring_invoice",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                        "unit": "month", "start_date": "2026-12-01"})
    number = created["data"]["number"]
    _hold(engine, "contract.pdf", PDF)
    card, _ = _play(engine, owner, "attach_files", {"document": number})
    assert ("Document", f"Schedule {number}") in _rows(card)
    read = door.act(engine, "list_attachments", {"document": number}, owner)
    assert read["data"]["count"] == 1 and read["data"]["files"][0]["name"] == "contract.pdf"


def test_list_with_no_files_says_so(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    read = door.act(engine, "list_attachments", {"document": inv["number"]}, owner)
    assert read["kind"] == "read", read
    assert read["data"] == {"number": inv["number"], "kind": "invoice", "count": 0, "files": []}
    assert read["text"] == f"Invoice {inv['number']} has no files."


def test_unknown_document_refuses_with_the_newest_numbers_as_choices(engine):
    owner = _owner(engine)
    from erpclaw_sales import tables as t

    with engine.connect() as conn:
        newest = conn.execute(select(t.invoice.c.number).order_by(
            t.invoice.c.posting_date.desc(), t.invoice.c.number.desc()).limit(10)).scalars().all()
    refused = _refuse(engine, owner, "list_attachments", {"document": "INV-2026-00999"})
    assert refused["code"] == "invoice_unknown"
    labels = [c["label"] for c in refused["choices"]]
    assert sorted(newest) == labels
    assert refused["choices"][0]["fields"] == {"document": labels[0]}
    refused = _refuse(engine, owner, "list_attachments", {"document": "EST-2026-00999"})
    assert refused["code"] == "estimate_unknown"


def test_tail_matching_several_documents_asks_which_one(engine):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    est = created["data"]["number"]
    _, created = _play(engine, owner, "create_recurring_invoice",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                        "unit": "month", "start_date": "2026-12-01"})
    sched = created["data"]["number"]
    tail = str(int(est.rsplit("-", 1)[-1]))
    assert sched.endswith(f"-{int(tail):05d}")
    refused = _refuse(engine, owner, "list_attachments", {"document": tail})
    assert refused["code"] == "invoice_unknown"
    assert "More than one document ends in" in refused["text"]
    labels = [c["label"] for c in refused["choices"]]
    assert est in labels and sched in labels


def test_copy_flag_defaults_to_yes_on_a_quote(engine):
    owner = _owner(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    number = created["data"]["number"]
    _hold(engine, "contract.pdf", PDF)
    card, _ = _play(engine, owner, "attach_files", {"document": number})
    assert ("Follow a conversion", "Yes") in _rows(card)
    assert {"field": "copy_to_invoice", "value": "yes", "why": "standard",
            "text": "Yes: you did not send copy_to_invoice, so the files follow a conversion."} in card["filled_in"]
    _hold(engine, "site.png", PNG)
    card, _ = _play(engine, owner, "attach_files",
                    {"document": number, "files": ["site.png"], "copy_to_invoice": False})
    assert ("Follow a conversion", "No") in _rows(card)
    assert card["filled_in"] == []
