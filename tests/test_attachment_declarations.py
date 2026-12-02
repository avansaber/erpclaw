"""A document carries files only when its plugin declares it.

Each declared type attaches, copies and removes through the core file
functions; a type no loaded plugin declares is refused naming the field;
two plugins declaring one type are refused at load; a manifest without
the new fields keeps its digest.
"""
from __future__ import annotations

import hashlib
import json

import pytest
from sqlalchemy import select

from erpclaw_core import attachments as core_attachments
from erpclaw_core import door
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.manifest import _DIGEST_DEFAULTS, DIGEST_OPTIONAL
from erpclaw_core.plugins import REGISTRY, Plugin, PluginRefused, Registry, load_plugins

import service_plugins
from file_samples import PDF


def _play(eng, owner, action, fields):
    """One approved card; the tests fail otherwise."""
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _hold(eng, name, data, person="owner"):
    with eng.begin() as conn:
        return core_uploads.hold(company_ctx(conn), person, name, data)


def _invoice(eng):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.status.in_(("submitted", "partly_paid", "paid"))).order_by(
            t.invoice.c.number).limit(1)).mappings().one())


def _estimate_id(eng, number):
    from erpclaw_core.plugins import call_service

    with eng.connect() as conn:
        return call_service(company_ctx(conn), "sales", "sales_quotes.get_estimate",
                            {"estimate_id": number})["id"]


def _schedule_id(eng, number):
    from erpclaw_sales import recurring as rec

    with eng.connect() as conn:
        return conn.execute(select(rec.recurring.c.id).where(
            rec.recurring.c.number == number)).scalar_one()


def _plug(name, **over):
    return Plugin(manifest=service_plugins.manifest(name, **over), kind="business-module",
                  artifact_digest="0" * 64)


def test_each_declared_type_attaches_copies_and_removes(engine):
    owner = door.person(engine)
    inv = _invoice(engine)
    _, made_est = _play(engine, owner, "create_estimate",
                        {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    est_number = made_est["data"]["number"]
    _, made_rec = _play(engine, owner, "create_recurring_invoice",
                        {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                         "unit": "month", "start_date": "2026-10-01"})
    rec_number = made_rec["data"]["number"]
    est_id, rec_id = _estimate_id(engine, est_number), _schedule_id(engine, rec_number)
    docs = [("sales_invoice", inv["id"]), ("sales_estimate", est_id), ("sales_recurring", rec_id)]
    held = [_hold(engine, f"doc-{i}.pdf", PDF + bytes((i,)))["id"] for i in range(3)]
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        for (kind, vid), uid in zip(docs, held):
            fresh = core_attachments.attach(ctx, person="owner", voucher_type=kind, voucher_id=vid,
                                            upload_ids=[uid])
            assert len(fresh) == 1 and fresh[0]["media_type"] == "application/pdf"
        for kind, vid in docs:
            assert len(core_attachments.files_for(ctx, kind, vid)) == 1
        copied = core_attachments.copy_files(ctx, person="owner",
                                             rows=core_attachments.files_for(ctx, "sales_invoice", inv["id"]),
                                             to_type="sales_estimate", to_id=est_id, operation_key=new_id())
        assert len(copied) == 1
        assert len(core_attachments.files_for(ctx, "sales_estimate", est_id)) == 2
        for kind, vid in docs:
            name = core_attachments.files_for(ctx, kind, vid)[0]["name"]
            gone = core_attachments.remove(ctx, person="owner", voucher_type=kind, voucher_id=vid, name=name)
            assert gone["removed_by"] == "owner"
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        for kind, vid in docs:
            assert core_attachments.files_for(ctx, kind, vid) == [] or kind == "sales_estimate"
        assert len(core_attachments.files_for(ctx, "sales_estimate", est_id)) == 1  # the copy stays


def test_a_type_no_loaded_plugin_declares_is_refused_naming_the_field(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(ValueError, match="voucher_type"):
            core_attachments.attach(ctx, person="owner", voucher_type="sales_invoice_draft",
                                    voucher_id="x", upload_ids=[])
        with pytest.raises(ValueError, match="voucher_type"):
            core_attachments.copy_files(ctx, person="owner", rows=[], to_type="sales_invoice_draft",
                                        to_id="x", operation_key=None)
        with pytest.raises(ValueError, match="voucher_type"):
            core_attachments.remove(ctx, person="owner", voucher_type="sales_invoice_draft",
                                    voucher_id="x", name="y")


def test_two_plugins_declaring_one_type_are_refused_at_load():
    load_plugins()
    first = _plug("plug_first", attachment_types=["shared_doc"])
    second = _plug("plug_second", attachment_types=["shared_doc"])
    with pytest.raises(PluginRefused, match="attachment type shared_doc"):
        Registry().fill([REGISTRY.plugins[n] for n in REGISTRY.order] + [first, second])


def test_a_manifest_without_the_new_fields_keeps_its_digest():
    plain = service_plugins.manifest("plug_plain")
    body = plain.model_dump(mode="json")
    new_fields = ("attachment_types", "upload_types")
    for key in new_fields:
        del body[key]
    # The digest as it was before the two fields existed: the other optional fields left out while empty or at
    # their default, as the manifest has always done.
    for key in DIGEST_OPTIONAL:
        if key not in new_fields and (not body[key] or body[key] == _DIGEST_DEFAULTS.get(key)):
            del body[key]
    before = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert plain.digest() == before
    assert service_plugins.manifest("plug_plain", attachment_types=["ex_doc"]).digest() != before
    assert service_plugins.manifest("plug_plain", upload_types=["text/csv"]).digest() != before


def test_a_planted_plugin_attaches_to_its_own_document(engine, monkeypatch):
    owner = door.person(engine)
    service_plugins.install(monkeypatch, engine, _plug("plug_docs", attachment_types=["plug_doc"]))
    held = _hold(engine, "plug.pdf", PDF)
    first, second = new_id(), new_id()
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        fresh = core_attachments.attach(ctx, person="owner", voucher_type="plug_doc", voucher_id=first,
                                        upload_ids=[held["id"]])
        assert [f["name"] for f in fresh] == ["plug.pdf"]
        copied = core_attachments.copy_files(ctx, person="owner",
                                             rows=core_attachments.files_for(ctx, "plug_doc", first),
                                             to_type="plug_doc", to_id=second, operation_key=new_id())
        assert len(copied) == 1
        gone = core_attachments.remove(ctx, person="owner", voucher_type="plug_doc", voucher_id=first,
                                       name="plug.pdf")
        assert gone["removed_by"] == "owner"
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert core_attachments.files_for(ctx, "plug_doc", first) == []
        assert len(core_attachments.files_for(ctx, "plug_doc", second)) == 1
