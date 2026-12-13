"""A credit note undone says so on its document: one line at the top, "Undone on <date>.", in the text, the html
and the PDF; its figures stay as they were. A credit note that stands carries no such line.

On the demo books (Stark Manufacturing, USD), through the door and the books server's document route, for Hooli,
whose demo history is all settled. Every expected figure is worked by hand: an invoice of 2 x Motor Housing Unit
at 100.00 is 200.00; a credit note of 1 takes back 100.00 and leaves 100.00 owed; once that note is undone the
invoice owes 200.00 again; a new note of the same 1 takes back 100.00 and leaves 100.00 owed.
"""
from __future__ import annotations

import asyncio
from decimal import Decimal

from sqlalchemy import select

from erpclaw_books_server.app import build_app
from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE, Settings, mint_open_token
from erpclaw_core import door
from erpclaw_sales import tables as t
from tests.sales_pdf.pdf_text import flat

CUSTOMER = "Hooli"
ONE = [{"item": "Motor Housing Unit", "quantity": "1"}]


def _play(eng, owner, action, fields, monkeypatch, day):
    """One approved card on the given business day; the test fails otherwise. The card and the result."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _state(eng, number):
    with eng.connect() as conn:
        row = conn.execute(select(t.invoice.c.outstanding, t.invoice.c.status).where(
            t.invoice.c.number == number)).one()
    return row.outstanding, row.status


def _read(eng, owner, number, form):
    out = door.act(eng, "get_invoice_document", {"invoice": number, "format": form}, owner)
    assert out["kind"] == "read", out
    return out


def _pdf(eng, owner, number):
    """The PDF a person opens in the browser: GET /documents/<number>.pdf on the books server (the open page,
    with its token's cookie)."""
    token = mint_open_token()
    app = build_app(eng, settings=Settings(listen="127.0.0.1:8001", host="127.0.0.1", port=8001,
                                           public_url="http://127.0.0.1:8001", tools=None,
                                           link_request="auto", open_page=True, open_token=token),
                    person_resolver=lambda ctx: owner).app
    path = f"/documents/{number}.pdf"
    messages: list = []
    scope = {"type": "http", "http_version": "1.1", "method": "GET", "scheme": "http", "path": path,
             "raw_path": path.encode(), "query_string": b"",
             "headers": [(b"content-length", b"0"), (b"cookie", f"{OPEN_TOKEN_COOKIE}={token}".encode())],
             "client": ("testclient", 50000), "server": ("testserver", 80)}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    asyncio.run(app(scope, receive, send))
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    body = b"".join(item.get("body", b"") for item in messages if item["type"] == "http.response.body")
    assert status == 200 and body.startswith(b"%PDF-"), (status, body[:200])
    return flat(body)


def _forms(eng, owner, number):
    """The credit note as the person sees it: the text, the html page and the PDF's text."""
    text, page = _read(eng, owner, number, "text"), _read(eng, owner, number, "html")
    return text, page, _pdf(eng, owner, number)


def test_an_undone_credit_note_says_undone_on_its_date_in_every_form_and_a_new_note_stands(engine, monkeypatch):
    """Render a credit note (no line); undo it, dated the day before the undo is approved; render again (the line
    under the title, in the text, the html and the PDF, with the undo's date, and every figure as before); then act
    again: a new credit note of the same 1 on the same invoice stands and carries no line, while the undone one keeps
    its line. The invoice's own document carries none."""
    eng, owner = engine, door.person(engine)
    _, made = _play(eng, owner, "create_invoice",
                    {"customer": CUSTOMER, "items": [{"item": "Motor Housing Unit", "quantity": "2", "rate": "100.00"}]},
                    monkeypatch, "2026-11-02")
    invoice = made["data"]["number"]
    assert _state(eng, invoice) == (Decimal("200.00"), "submitted")
    _, credited = _play(eng, owner, "create_credit_note", {"invoice": invoice, "items": ONE}, monkeypatch,
                        "2026-11-05")
    note = credited["data"]["number"]
    assert _state(eng, invoice)[0] == Decimal("100.00")

    # the note stands: no line in any form
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-06")
    text, page, pdf = _forms(eng, owner, note)
    assert text["text"].startswith("Credit Note. Stark Manufacturing."), text["text"]
    assert "Undone" not in text["text"] and "Undone" not in page["data"]["html"] and "Undone" not in pdf
    assert (text["data"]["total"], text["data"]["outstanding"]) == ("100.00", "0.00")
    assert "Total 100.00." in text["text"] and "Total 100.00." in page["data"]["html"]

    # undo it on the 9th, dated the 8th: the card names the reversal date, and the invoice owes 200.00 again
    card, _ = _play(eng, owner, "reverse_credit_note", {"credit_note": note, "date": "2026-11-08"}, monkeypatch,
                    "2026-11-09")
    rows = {r["label"]: r["value"] for r in card["rows"]}
    assert (rows["Credit note"], rows["Reversal date"], rows["Outstanding after"]) == \
        (note, "08 Nov 2026", "200.00 USD"), rows
    assert _state(eng, invoice) == (Decimal("200.00"), "submitted")

    # rendered on a later day: the line carries the undo's date, under the title; nothing else changes
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-12")
    line = "Undone on 08 Nov 2026."
    undone_text, undone_page, undone_pdf = _forms(eng, owner, note)
    assert undone_text["text"] == text["text"].replace("Credit Note. ", f"Credit Note. {line} ", 1)
    assert undone_text["data"] == text["data"]
    assert undone_page["data"]["html"] == page["data"]["html"].replace(
        "<h1>Credit Note</h1>", f"<h1>Credit Note</h1><p>{line}</p>", 1)
    assert undone_page["text"] == page["text"]
    assert undone_pdf.startswith(f"Credit Note {line} Stark Manufacturing"), undone_pdf[:120]
    assert undone_pdf.replace(f"{line} ", "", 1) == pdf
    assert undone_text["text"].count("Undone") == undone_page["data"]["html"].count("Undone") \
        == undone_pdf.count("Undone") == 1

    # act again: a new note of the same 1 stands and takes back 100.00; it carries no line, the undone one keeps it
    card, credited = _play(eng, owner, "create_credit_note", {"invoice": invoice, "items": ONE}, monkeypatch,
                           "2026-11-12")
    second = credited["data"]["number"]
    assert second != note
    assert _state(eng, invoice)[0] == Decimal("100.00")
    second_text, second_page, second_pdf = _forms(eng, owner, second)
    assert second_text["text"].startswith("Credit Note. Stark Manufacturing."), second_text["text"]
    assert "Undone" not in second_text["text"] and "Undone" not in second_page["data"]["html"] \
        and "Undone" not in second_pdf
    assert (second_text["data"]["total"], second_text["data"]["outstanding"]) == ("100.00", "0.00")
    assert _forms(eng, owner, note)[0]["text"] == undone_text["text"]
    invoice_text, invoice_page, invoice_pdf = _forms(eng, owner, invoice)
    assert "Undone" not in invoice_text["text"] and "Undone" not in invoice_page["data"]["html"] \
        and "Undone" not in invoice_pdf
    assert invoice_text["data"]["outstanding"] == "100.00"
