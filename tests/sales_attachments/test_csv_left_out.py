"""A held CSV stays out of the sales file cards.

With no names, the card picks only files a document can carry, and a held
CSV is not counted for "more than 5"; named, it is refused at the card, as
the core attach refuses it before writing anything.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import attachments as core_attachments
from erpclaw_core import door
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import Plugin

import service_plugins
from file_samples import PDF

CSV = b"name,amount\nacme,12.50\n"
CSV_REFUSED = ("data.csv is a CSV file. A document carries PDF, PNG or JPEG files only; nothing was "
               "changed.")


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


def _invoice(eng):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.status.in_(("submitted", "partly_paid", "paid"))).order_by(
            t.invoice.c.number).limit(1)).mappings().one())


def _reader(monkeypatch, engine):
    plugin = Plugin(manifest=service_plugins.manifest("csv_reader", upload_types=["text/csv"]),
                    kind="business-module", artifact_digest="0" * 64)
    service_plugins.install(monkeypatch, engine, plugin)


def _held_names(eng, person="owner"):
    with eng.connect() as conn:
        return sorted(u["name"] for u in core_uploads.held(company_ctx(conn), person))


def test_attach_without_names_skips_a_held_csv(engine, monkeypatch):
    owner, inv = door.person(engine), _invoice(engine)
    _reader(monkeypatch, engine)
    _hold(engine, "contract.pdf", PDF)
    _hold(engine, "data.csv", CSV)
    card, posted = _play(engine, owner, "attach_files", {"document": inv["number"]})
    assert posted["data"] == {"number": inv["number"], "files": ["contract.pdf"]}
    assert [r["value"] for r in card["rows"] if r["label"] == "File"] == [
        f"contract.pdf ({len(PDF)} bytes, PDF)"]
    assert _held_names(engine) == ["data.csv"]


def test_a_held_csv_is_not_counted_for_more_than_five(engine, monkeypatch):
    owner, inv = door.person(engine), _invoice(engine)
    _reader(monkeypatch, engine)
    for i in range(5):
        _hold(engine, f"page-{i}.pdf", PDF + bytes((i,)))
    _hold(engine, "data.csv", CSV)
    card, posted = _play(engine, owner, "attach_files", {"document": inv["number"]})
    assert len(posted["data"]["files"]) == 5
    assert not any("another card" in w for w in card["warnings"])
    assert _held_names(engine) == ["data.csv"]


def test_a_named_csv_is_refused_at_the_card(engine, monkeypatch):
    owner, inv = door.person(engine), _invoice(engine)
    _reader(monkeypatch, engine)
    _hold(engine, "contract.pdf", PDF)
    _hold(engine, "data.csv", CSV)
    refused = _refuse(engine, owner, "attach_files", {"document": inv["number"], "files": ["data.csv"]})
    assert refused["code"] == "file_type_refused"
    assert refused["text"] == CSV_REFUSED
    assert _held_names(engine) == ["contract.pdf", "data.csv"]


def test_core_attach_refuses_a_csv_before_any_write(engine, monkeypatch):
    owner, inv = door.person(engine), _invoice(engine)
    _reader(monkeypatch, engine)
    pdf = _hold(engine, "contract.pdf", PDF)
    csv = _hold(engine, "data.csv", CSV)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            core_attachments.attach(ctx, person="owner", voucher_type="sales_invoice", voucher_id=inv["id"],
                                    upload_ids=[pdf["id"], csv["id"]])
    assert caught.value.code == "file_type_refused"
    assert str(caught.value) == CSV_REFUSED
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert core_attachments.files_for(ctx, "sales_invoice", inv["id"]) == []
        assert sorted(u["id"] for u in core_uploads.held(ctx, "owner")) == sorted([pdf["id"], csv["id"]])
