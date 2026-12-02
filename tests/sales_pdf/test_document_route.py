"""The page route through the registry, and planted documents."""
from __future__ import annotations

import asyncio
import base64
from pathlib import Path

import pytest

from erpclaw_core import door, plugins
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.db import read_only
from erpclaw_core.documents.model import DocumentModel
from erpclaw_core.declarations import DocumentDecl
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin, PluginRefused, Registry

from test_pdf_route import _build, _call, _people, _play, _sign_in


def _pdf(engine, number: str) -> bytes:
    import erpclaw_sales_documents.documents as documents

    with read_only(engine) as conn:
        out = documents.render_pdf_fn(company_ctx(conn), documents.RenderPdfIn(number=number))
    return base64.b64decode(out["pdf"])


def test_route_serves_invoice_credit_and_quote(engine):
    async def scenario():
        owner = door.person(engine)
        _, posted = _play(engine, owner, "create_invoice",
                          {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
        inv = posted["data"]["number"]
        _, cred = _play(engine, owner, "create_credit_note",
                        {"invoice": inv, "everything": True})
        note = cred["data"]["number"]
        _, created = _play(engine, owner, "create_estimate",
                           {"customer": "Hooli",
                            "items": [{"item": "Copper Wire", "quantity": "2"}]})
        quote = created["data"]["number"]
        people_owner, _, _ = _people(engine)
        built = _build(engine, people_owner, open_page=False)
        cookies = await _sign_in(built.app, engine, "owner")
        for number, word in ((inv, "Invoice"), (note, "Credit-Note"), (quote, "Quote")):
            status, hdrs, _, payload = await _call(
                built.app, "GET", f"/documents/{number}.pdf", cookies)
            assert status == 200, number
            assert hdrs["content-type"] == "application/pdf"
            assert hdrs["content-disposition"] == f'inline; filename="{word}-{number}.pdf"'
            assert payload == await asyncio.to_thread(_pdf, engine, number)

    asyncio.run(scenario())


def test_route_unknown_series_and_number_are_404(engine):
    async def scenario():
        owner, _, _ = _people(engine)
        built = _build(engine, owner, open_page=False)
        cookies = await _sign_in(built.app, engine, "owner")
        for number in ("ZZ-2026-00001", "INV-2026-99999", "EST-2026-99999", "CN-2026-99999"):
            status, _, _, payload = await _call(
                built.app, "GET", f"/documents/{number}.pdf", cookies)
            assert status == 404, number
            assert payload == b"Not found"

    asyncio.run(scenario())


def test_route_with_plugin_off_is_404(engine):
    async def scenario():
        with engine.begin() as conn:
            plugins.disable_plugin(conn, "sales_documents")
        owner, _, _ = _people(engine)
        built = _build(engine, owner, open_page=False)
        cookies = await _sign_in(built.app, engine, "owner")
        status, _, _, payload = await _call(
            built.app, "GET", "/documents/INV-2025-00001.pdf", cookies)
        assert status == 404
        assert payload == b"Not found"

    asyncio.run(scenario())


class _Number(ServiceModel):
    number: str


def _planted_manifest(name="planted", series="ZZ", kind="planted_kind", model="planted_model",
                      own_series=True):
    return Manifest(
        name=name, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{name}",
        licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
        engine=">=0.0.1", after_core_revision="0001", depends={}, conflicts=[], owned_tables=[],
        contracts={}, calls=[], events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
        capabilities=Capabilities(network=[], files=[]), metrics=[],
        services=[ServiceDecl(name=model, effect="read")],
        series=[series] if own_series else [],
        documents=[DocumentDecl(kind=kind, series=series, model=model)])


def _planted_model_dict(number="ZZ-2026-00001"):
    return {"kind": "planted_kind", "template": "planted-pdf/1", "title": "Planted",
            "number": number, "date": "2026-11-15", "currency": "USD", "file_word": "Planted",
            "parties": [], "references": [f"{number}, dated 15 Nov 2026."], "currency_line": False,
            "lines": [], "closing": True}


def test_planted_document_serves_and_hub_knows_nothing(engine, monkeypatch):
    def fn(ctx, inp):
        return _planted_model_dict()

    service = Service("planted_model", "read", _Number, DocumentModel, fn)
    manifest = _planted_manifest()
    planted = Plugin(manifest=manifest, kind="business-module", contracts=[], title="Planted",
                     adds="", sends="", services=[service], artifact_digest="0" * 64)
    monkeypatch.setitem(plugins.REGISTRY.plugins, "planted", planted)
    monkeypatch.setitem(plugins.REGISTRY.services, "planted.planted_model", service)
    with engine.begin() as conn:
        plugins.install_record(conn, planted)

    async def scenario():
        owner, _, _ = _people(engine)
        built = _build(engine, owner, open_page=False)
        cookies = await _sign_in(built.app, engine, "owner")
        status, hdrs, _, payload = await _call(
            built.app, "GET", "/documents/ZZ-2026-00001.pdf", cookies)
        assert status == 200
        assert hdrs["content-type"] == "application/pdf"
        assert payload.startswith(b"%PDF-")
        from erpclaw_core.documents.branding import branding as hub_branding
        from erpclaw_core.documents.pdf import render_pdf as hub_render

        with read_only(engine) as conn:
            ctx = company_ctx(conn)
            expected, _ = hub_render(DocumentModel.model_validate(_planted_model_dict()),
                                     hub_branding(ctx))
        assert payload == expected

    asyncio.run(scenario())
    root = Path(__file__).resolve().parents[2]
    hub = root / "packages" / "erpclaw-core" / "src" / "erpclaw_core" / "documents"
    for path in hub.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "planted_kind" not in text and "ZZ-2026" not in text, path.name


class _Loose(ServiceModel):
    model_config = {"extra": "allow"}


def _plant_broken(engine, monkeypatch, output_model) -> None:
    """A planted plugin whose model service answers with a broken model, on in these books."""
    def fn(ctx, inp):
        return {"kind": "broken"}

    service = Service("planted_model", "read", _Number, output_model, fn)
    planted = Plugin(manifest=_planted_manifest(), kind="business-module", contracts=[], title="Planted",
                     adds="", sends="", services=[service], artifact_digest="0" * 64)
    monkeypatch.setitem(plugins.REGISTRY.plugins, "planted", planted)
    monkeypatch.setitem(plugins.REGISTRY.services, "planted.planted_model", service)
    with engine.begin() as conn:
        plugins.install_record(conn, planted)


def _resolve_refusal(engine) -> Refusal:
    from erpclaw_core.documents.registry import resolve

    with read_only(engine) as conn:
        with pytest.raises(Refusal) as exc:
            resolve(company_ctx(conn), "ZZ-2026-00001")
    return exc.value


def test_planted_model_service_that_breaks_its_own_model_is_refused(engine, monkeypatch):
    _plant_broken(engine, monkeypatch, DocumentModel)
    refusal = _resolve_refusal(engine)
    assert refusal.code == "document_model_bad"
    assert "ZZ-2026" not in str(refusal.message)


def test_planted_broken_model_is_500(engine, monkeypatch):
    _plant_broken(engine, monkeypatch, _Loose)
    refusal = _resolve_refusal(engine)
    assert refusal.code == "document_model_bad"
    assert "ZZ-2026" not in str(refusal.message)

    async def scenario():
        owner, _, _ = _people(engine)
        built = _build(engine, owner, open_page=False)
        cookies = await _sign_in(built.app, engine, "owner")
        status, _, _, _ = await _call(built.app, "GET", "/documents/ZZ-2026-00001.pdf", cookies)
        assert status == 500

    asyncio.run(scenario())


def test_two_declarations_on_one_series_are_refused():
    plugins.load_plugins()
    first = Plugin(manifest=_planted_manifest(name="first", kind="first_kind"), kind="business-module",
                   contracts=[], title="", adds="", sends="",
                   services=[Service("planted_model", "read", _Number, DocumentModel,
                                     lambda ctx, inp: _planted_model_dict())],
                   artifact_digest="0" * 64)
    second = Plugin(manifest=_planted_manifest(name="second", kind="second_kind", own_series=False),
                    kind="business-module", contracts=[], title="", adds="", sends="",
                    services=[Service("planted_model", "read", _Number, DocumentModel,
                                      lambda ctx, inp: _planted_model_dict())],
                    artifact_digest="0" * 64)
    registry = Registry()
    with pytest.raises(PluginRefused) as exc:
        registry.fill([plugins.REGISTRY.plugins[n] for n in plugins.REGISTRY.order] + [first, second])
    assert "document series" in str(exc.value)
