"""The supplier and payment-days cards from a stand-in model's tool calls.

The stand-in model service gets the tool list the books server offers, as a
chat program sends it, and answers with a scripted call of each tool. The test
plays each call on the books server as the chat program does (the `books_`
prefix off, the arguments as the model wrote them): a write answers
`card_waits` and its approved card changes the books; the supplier read
answers at once.
"""
from __future__ import annotations

import asyncio
import json
import urllib.request

import pytest
from sqlalchemy import select

import chatside.mock_model as mock_model
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_purchases import tables as t

TODAY = "2026-11-18"
PREFIX = "books_"
IBAN = "DE75512108001245126199"
SCRIPT = [
    {"call": {"name": "books_add_customer", "arguments": {"name": "Hooli", "payment_days": 14}}},
    {"call": {"name": "books_change_customer", "arguments": {"customer": "Hooli", "payment_days": 21}}},
    {"call": {"name": "books_add_supplier",
              "arguments": {"name": "Acme", "code": "SUP-0007", "tax_number": "DE-123",
                            "currency": "EUR", "payment_days": 30}}},
    {"call": {"name": "books_change_supplier",
              "arguments": {"supplier": "Acme", "phone": "0113 496 0000", "on_hold": True,
                            "hold_until": "2026-12-15"}}},
    {"call": {"name": "books_set_supplier_bank",
              "arguments": {"supplier": "Acme", "label": "main", "iban": IBAN, "bic": "BFSWDE33"}}},
    {"call": {"name": "books_get_supplier", "arguments": {"supplier": "Acme"}}},
]


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Supplier Model Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _model_call(base_url: str, tools: list[dict]) -> tuple[str, dict]:
    """One request to the stand-in model with the offered tools; its tool call."""
    payload = json.dumps({"model": "mock-small", "stream": True, "tools": tools,
                          "messages": [{"role": "user", "content": "suppliers"}]}).encode()
    request = urllib.request.Request(base_url + "/v1/chat/completions", data=payload,
                                     headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=10) as response:
        body = response.read().decode("utf-8")
    for line in body.splitlines():
        if not line.startswith("data: ") or line == "data: [DONE]":
            continue
        for choice in json.loads(line[len("data: "):]).get("choices", []):
            for call in choice.get("delta", {}).get("tool_calls") or []:
                return call["function"]["name"], json.loads(call["function"]["arguments"])
    raise AssertionError(f"the stand-in model made no call: {body}")


def _card_for(eng, contract):
    """The newest proposed card of a contract: its id and digest."""
    with eng.connect() as conn:
        row = conn.execute(select(m.approval.c.id, m.approval.c.digest).where(
            m.approval.c.contract == contract).order_by(m.approval.c.created_at.desc())).first()
    assert row is not None, contract
    return row[0], row[1]


def test_stand_in_model_calls_make_the_supplier_cards_and_read(books):
    from mcp import Client

    from erpclaw_books_server.app import build_app
    from erpclaw_books_server.settings import Settings

    eng, owner = books
    server, base_url = mock_model.start(SCRIPT)
    texts = []
    read = {}

    async def scenario():
        settings = Settings(listen="127.0.0.1:8001", host="127.0.0.1", port=8001,
                            public_url="http://127.0.0.1:8001", tools=None,
                            link_request="auto", open_page=True, open_token="5" * 43)
        built = build_app(eng, settings=settings, person_resolver=lambda ctx: owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            listed = await client.list_tools()
            tools = [{"type": "function", "function": {"name": PREFIX + tool.name,
                                                       "description": tool.description,
                                                       "parameters": tool.input_schema}}
                     for tool in listed.tools]
            for turn in range(len(SCRIPT)):
                name, arguments = await asyncio.to_thread(_model_call, base_url, tools)
                assert name.startswith(PREFIX), name
                action = name[len(PREFIX):]
                result = await client.call_tool(action, arguments,
                                                meta={"ai.opencode/sessionID": f"supplier-model-{turn}"})
                assert result.is_error is False
                out = json.loads(result.content[0].text)
                if action == "get_supplier":
                    assert out["kind"] == "read", out
                    read.update(out)
                    continue
                assert out["kind"] == "card_waits" and out["action"] == action, out
                card_id, digest = _card_for(eng, action)
                posted = door.approve(eng, card_id, digest, owner)
                assert posted["kind"] == "posted", posted
                texts.append(posted["text"])

    try:
        asyncio.run(scenario())
    finally:
        server.shutdown()
    offered = {tool["function"]["name"]: tool["function"] for tool in server.requests[0]["tools"]}
    for tool in ("books_add_customer", "books_change_customer", "books_add_supplier", "books_change_supplier"):
        assert offered[tool]["parameters"]["properties"]["payment_days"]["type"] == "integer", tool
    assert offered["books_set_supplier_bank"]["parameters"]["required"] == ["supplier", "label"]
    assert offered["books_get_supplier"]["parameters"]["required"] == ["supplier"]
    assert texts[0] == "Added Hooli as a customer."
    assert texts[2] == "Added Acme as a supplier, code SUP-0007."
    assert texts[4] == "Set bank account main of Acme."
    assert read["text"].splitlines() == [
        "Acme (SUP-0007)", "Email: none", "Phone: 0113 496 0000", "City: none", "Tax number: DE-123",
        "Currency: EUR", "Payment days: 30", "On hold: yes, until 15 Dec 2026",
        "Bank main: IBAN DE75 5121 0800 1245 1261 99, BIC BFSWDE33"]
    with eng.connect() as conn:
        hooli = conn.execute(select(m.party).where(m.party.c.name == "Hooli")).mappings().one()
        acme = conn.execute(select(m.party).where(m.party.c.name == "Acme")).mappings().one()
        banks = conn.execute(select(t.supplier_bank.c.label, t.supplier_bank.c.iban).where(
            t.supplier_bank.c.supplier_id == acme["id"])).all()
    assert hooli["payment_days"] == 21
    assert (acme["code"], acme["currency"], acme["payment_days"], acme["on_hold"],
            acme["hold_until"].isoformat()) == ("SUP-0007", "EUR", 30, True, "2026-12-15")
    assert [tuple(row) for row in banks] == [("main", IBAN)]
