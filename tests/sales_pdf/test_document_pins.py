"""Fixed document outputs, pinned by hash.

Each case renders one document through the reads and the PDF service and
pins the sha256 of the text, the HTML and the PDF bytes. The same inputs
must give the same bytes after the move onto the shared renderer.
"""
from __future__ import annotations

import base64
import hashlib

from erpclaw_core import door
from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only

DAY = "2026-11-15"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _read(eng, owner, action, fields):
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "read", out
    return out


def _pdf(eng, number: str) -> bytes:
    import erpclaw_sales_documents.documents as documents

    with read_only(eng) as conn:
        ctx = company_ctx(conn)
        out = documents.render_pdf_fn(ctx, documents.RenderPdfIn(number=number))
    raw = base64.b64decode(out["pdf"])
    assert hashlib.sha256(raw).hexdigest() == out["sha256"]
    assert len(raw) == out["size"]
    return raw


def _sha_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _check_invoice(eng, owner, number: str, text_sha: str, html_sha: str, pdf_sha: str) -> None:
    text = _read(eng, owner, "get_invoice_document", {"invoice": number, "format": "text"})["text"]
    html = _read(eng, owner, "get_invoice_document",
                 {"invoice": number, "format": "html"})["data"]["html"]
    pdf = _pdf(eng, number)
    assert _sha_text(text) == text_sha
    assert _sha_text(html) == html_sha
    assert _sha_bytes(pdf) == pdf_sha


def _check_quote(eng, owner, number: str, text_sha: str, html_sha: str, pdf_sha: str) -> None:
    text = _read(eng, owner, "get_estimate_document", {"estimate": number, "format": "text"})["text"]
    html = _read(eng, owner, "get_estimate_document",
                 {"estimate": number, "format": "html"})["data"]["html"]
    pdf = _pdf(eng, number)
    assert _sha_text(text) == text_sha
    assert _sha_text(html) == html_sha
    assert _sha_bytes(pdf) == pdf_sha


def test_seed_invoice(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    _check_invoice(engine, owner, "INV-2025-00001",
                   "41e5291d611e792f3a93b0d719eae31a3bc7df109f6c478998763be71093e64f",
                   "bceb88313d4485755aac046b5927c4186f1f9a8d61b63b0b7d5563f86fb2ef06",
                   "ef265a56c03ced80d5737e39b9b908788ea0ab8e97cffd6480497d1f1ea682d6")


def test_draft_invoice(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    _check_invoice(engine, owner, "INV-2026-00008",
                   "dcdff7678d5ef8e70c8740c8cc32926110dd5dc66c7696022b1b8ba2e3cc538f",
                   "2ea4628208efb21ae625e7f21067447f52b5397885ae3ef5026b21557e65804c",
                   "029456b0ed7f622e82b625bd567347fe4d6b467fd3ad68632d1fee65109d2cd0")


def test_cancelled_invoice(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    _check_invoice(engine, owner, "INV-2026-00007",
                   "d959fa2bdfd2a0f298cdd5fe0badf73b08c00871872dc1f96368ecbc04bc720f",
                   "0ec7059f9ed96ef89fde9a37ee7c78a43c17001e560c5c6c137552177351f0fc",
                   "0c8bb9a93cfecc39daf5c207d32adee1b41d3e985e66ef7157c94080546d1c2d")


def test_credit_note(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    _, cred = _play(engine, owner, "create_credit_note",
                    {"invoice": posted["data"]["number"], "everything": True})
    _check_invoice(engine, owner, cred["data"]["number"],
                   "a1179765565adc072d778ed4beed8ba2f6a873ba4e7bcab1d2318747808db279",
                   "19b0dac8be7d207b5b1e09933cbe4e5a87957c013ab7f26b7da33e7b8ce3ad99",
                   "a7091a4f76308b0a0b6c11000220332a4be1492fc9818197db663073e285ada4")


def test_quote(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    _, created = _play(engine, owner, "create_estimate",
                       {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}]})
    _check_quote(engine, owner, created["data"]["number"],
                 "3c31755a4d54246180ff686af36904c936f2012bc458cd85fd2a738697bcc271",
                 "41ae867eb890bd2187d145351071b944e4d13517d9aaa181e9cb6f0bca50eebb",
                 "08e363ef27d3556f2c42d3b07f88216a78a877a9bbed9ce4e6dd9c2be2d411f2")


def test_two_added_taxes(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    _play(engine, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"})
    _play(engine, owner, "add_tax_rate", {"name": "CITY", "kind": "sale", "rate": "10"})
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli",
                       "items": [{"item": "Copper Wire", "quantity": "1", "taxes": ["VAT"]},
                                 {"item": "Circuit Board", "quantity": "1", "taxes": ["CITY"]}]})
    _check_invoice(engine, owner, posted["data"]["number"],
                   "af4cedd400f1f62e302cb630223cfdac07a38ff99d76bcf47dc8b99013df39e2",
                   "d0beb04ef120d0f9cf547569c3dae5216103812d8d49bda6bab6244892372d52",
                   "3beb053cbfcb20679fcab4ac8e9d84f0f3f2f1099c77919d7c2b9c1ec883349e")


def test_included_tax(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    _play(engine, owner, "add_tax_rate",
          {"name": "VATIN", "kind": "sale", "rate": "20", "price_included": True})
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli",
                       "items": [{"item": "Copper Wire", "quantity": "1", "taxes": ["VATIN"]}]})
    _check_invoice(engine, owner, posted["data"]["number"],
                   "3a69bc94f6e51659344e0805026052926bf4ff1c8c276640c9dfa55e9d6ce25f",
                   "6e18ef2452cf4bfac719f9d75a4cca00ea5f7ffe1fa283bdc554b5d8113abcbc",
                   "e2b40ae80fb9f22f50253ac1e74cf378864e619ef9f20ac5d6b501d9e9d72a11")


def test_discount(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                       "discount_percent": 10})
    _check_invoice(engine, owner, posted["data"]["number"],
                   "a06f9c2ea1b6ba25b53402f379325f4bdf90b37b8dfe59704996469b81c805ce",
                   "9bde33f358ca8b19dfdb1d4c91afd90da26e54da4b3039d15b4eda6bc40e7994",
                   "dcc19982668b9019d2e5d5843e603c6a9894f8fd270ea1d570572b4c040fc901")


def test_eur_invoice(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    _play(engine, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.1", "date": "2025-01-01"})
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli", "currency": "EUR",
                       "items": [{"item": "Copper Wire", "quantity": "2", "rate": "28"},
                                 {"item": "Circuit Board", "quantity": "1", "rate": "45"}]})
    _check_invoice(engine, owner, posted["data"]["number"],
                   "b595f6e35814f123c3130163285e790a3ee4443a58a969e1bd195a4732138a80",
                   "078a65d90cc6a7b5418806ae74fa7d8330f46f5907921a7816ea77f8493138aa",
                   "287b3eab96b90493e7f93a3f269027d2399cf7fd542c71b045af00e623c906c3")


def test_kwd_invoice(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    _play(engine, owner, "set_exchange_rate", {"currency": "KWD", "rate": "3.25", "date": "2025-01-01"})
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Hooli", "currency": "KWD",
                       "items": [{"item": "Copper Wire", "quantity": "2", "rate": "28"},
                                 {"item": "Circuit Board", "quantity": "1", "rate": "45"}]})
    _check_invoice(engine, owner, posted["data"]["number"],
                   "e2cd6e37544413da869e9c042a72d7b900ce8ef11306fddc5a16271ac3e06008",
                   "42ebef404212743a3b1afa06f7f02fddb366b9c8b8a30dcd8c8d6f6751f9c4ab",
                   "cc357a3ff011c668afc9f548d279e254b338551b65058f72842b723a5b6d3d65")


def test_us_profile_with_billing_address(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    _play(engine, owner, "set_company_profile",
          {"address_line1": "12 Main Street", "address_line2": "Suite 400", "city": "Springfield",
           "postcode": "01101", "country": "US", "email": "books@example.test",
           "phone": "+1-555-0100", "tax_number": "US-12345"})
    _play(engine, owner, "set_billing_address",
          {"customer": "Acme Corporation", "address_line1": "44 Mill Lane", "city": "Springfield",
           "postcode": "01102", "country": "US"})
    _check_invoice(engine, owner, "INV-2025-00001",
                   "41e5291d611e792f3a93b0d719eae31a3bc7df109f6c478998763be71093e64f",
                   "bceb88313d4485755aac046b5927c4186f1f9a8d61b63b0b7d5563f86fb2ef06",
                   "1e0d368c92a9dec1427cd4f02dbe868e31d71104e9df99e0d5d4bc13e8d8c25f")


def test_profile_elsewhere(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    _play(engine, owner, "set_company_profile",
          {"address_line1": "12 Hauptstrasse", "city": "Berlin", "postcode": "10115",
           "country": "DE", "email": "books@example.test", "phone": "+49-30-0100",
           "tax_number": "DE-12345"})
    _check_invoice(engine, owner, "INV-2025-00001",
                   "41e5291d611e792f3a93b0d719eae31a3bc7df109f6c478998763be71093e64f",
                   "bceb88313d4485755aac046b5927c4186f1f9a8d61b63b0b7d5563f86fb2ef06",
                   "1687a2b7af457d9612c963a6bcceba80ae1ade1ad9fff52ed12b8443f6bac306")


def test_twenty_lines(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    filler = "Coupling assembly with flanged stainless housing rated for continuous duty, item"
    for i in range(3):
        _play(engine, owner, "add_item",
              {"name": f"{filler} {i}", "price": "10.00", "unit": "each", "kind": "service"})
    items = [{"item": f"{filler} {i % 3}", "quantity": "1"} for i in range(20)]
    _, posted = _play(engine, owner, "create_invoice", {"customer": "Hooli", "items": items})
    _check_invoice(engine, owner, posted["data"]["number"],
                   "64a4c357c78dd535f31293866fb78c2e791320e8e614fc1acb9575aff9066502",
                   "8ba43c21e3da5a72f26c8d3027fc70e6a8a1079f68418b706542160a9d70485b",
                   "162f0d38424e62d7189cc05c624a117496ef43cd38b2828f887b90bf18efdf83")


def test_unicode_customer_name(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    owner = door.person(engine)
    _play(engine, owner, "add_customer", {"name": "Zoë Ångström-Núñez", "email": "zoe@example.test"})
    _, posted = _play(engine, owner, "create_invoice",
                      {"customer": "Zoë Ångström-Núñez",
                       "items": [{"item": "Copper Wire", "quantity": "1"}]})
    _check_invoice(engine, owner, posted["data"]["number"],
                   "ce9de4ce3bab9ebddf976a17990bbdcbbd5cdccfdb257ca13e883914565c842a",
                   "0f99a0695f41ad428584aab52688c14db406a2240865b0f030b4b242708ddc25",
                   "ec82aeb4502ded5e8916c2c86f1b951a49943bba04ca2d09375c5bfbe6af5960")
