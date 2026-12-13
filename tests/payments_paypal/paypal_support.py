"""Shared helpers for the PayPal tests: recorded replies, a planted transport, and pay links made by the card.

The folder's tests import the fixtures from here by name; this module is not a
conftest, so it never shadows the suite's top conftest.
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from erpclaw_core import connector_call, connector_keys, door
from erpclaw_core.common import company_ctx
from erpclaw_core.secrets import SecretValue

from erpclaw_payments import links as L
from erpclaw_payments import tables as t

HOST = "api-m.paypal.com"
SANDBOX = "api-m.sandbox.paypal.com"
TOKEN_PATH = "/v1/oauth2/token"
CLIENT_ID = "paypal-client-id-for-tests"
CLIENT_SECRET = "paypal-client-secret-for-tests"
TOKEN = "paypal-token-for-tests"


class Replies:
    """The recorded replies of one test: one folder for each host, one file for each call."""

    def __init__(self, folder):
        self.folder = folder

    def write(self, name: str, obj, host: str = HOST) -> None:
        where = self.folder / host
        where.mkdir(parents=True, exist_ok=True)
        (where / name).write_text(json.dumps(obj), encoding="utf-8")


@pytest.fixture
def replies(tmp_path, monkeypatch):
    """Recorded replies for marked books; the network is never reached."""
    folder = tmp_path / "replies"
    folder.mkdir()
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(folder))

    def explode(request):
        raise AssertionError(f"a recorded test reached the network: {request!r}")

    monkeypatch.setattr(connector_call, "_send_keyed", explode)
    return Replies(folder)


class Planted:
    """A stand-in transport: the token step answers from `token`, every other call from the queue in order."""

    def __init__(self, token=(200, {"access_token": TOKEN, "token_type": "Bearer", "expires_in": 3600})):
        self.token = token
        self.queue: list = []
        self.calls: list = []

    def answers(self, *answers) -> "Planted":
        self.queue.extend(answers)
        return self

    def __call__(self, request):
        self.calls.append(request)
        if request.url.split("?", 1)[0].endswith(TOKEN_PATH):
            status, body = self.token
        else:
            if not self.queue:
                raise AssertionError(f"no answer planted for {request!r}")
            status, body = self.queue.pop(0)
        if isinstance(body, Exception):
            raise body
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return status, raw

    def data_calls(self) -> list:
        return [c for c in self.calls if not c.url.split("?", 1)[0].endswith(TOKEN_PATH)]


@pytest.fixture
def planted(monkeypatch):
    """Live calls to a planted transport, with both PayPal keys installed and no token kept from before."""
    monkeypatch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR", raising=False)
    monkeypatch.setattr(connector_call, "_token_cache", {})
    fake = Planted()
    monkeypatch.setattr(connector_call, "_send_keyed", fake)
    connector_keys.install({("payments", "paypal_client_id"): SecretValue(CLIENT_ID),
                            ("payments", "paypal_client_secret"): SecretValue(CLIENT_SECRET)})
    yield fake
    connector_keys.clear()


def body_of(request) -> dict:
    return json.loads(request.body.decode("utf-8"))


def header(request, name: str) -> str | None:
    for key, value in request.headers:
        if key.lower() == name.lower():
            return value
    return None


def post(engine, action: str, fields: dict) -> dict:
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def switch_on(engine) -> None:
    """The payments plugin switched on, so the cards that change an invoice switch its pay link off."""
    owner = door.person(engine)
    card = door.act(engine, "switch_on_plugin", {"plugin": "payments"}, owner)
    if card["kind"] == "card":
        done = door.approve(engine, card["card_id"], card["digest"], owner)
        assert done["kind"] == "posted", done


def make_invoice(engine, customer: str = "Hooli", item: str = "Copper Wire", qty: str = "2") -> str:
    """A new open invoice by its card; Copper Wire at 28.00 makes 56.00 for two."""
    done = post(engine, "create_invoice", {"customer": customer, "items": [{"item": item, "quantity": qty}]})
    return done["data"]["number"]


def make_link(engine, number: str, key: str) -> dict:
    """Commit a PayPal pay link for an invoice under an operation key, as the approved card does."""
    with engine.begin() as conn:
        result = L.commit_make_pay_link(company_ctx(conn), L.MakePayLink(invoice=number, provider="paypal"), key)
    return result.data


def link_row(engine, number: str) -> dict:
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(select(t.link).where(
            t.link.c.invoice_number == number).order_by(t.link.c.created_at)).mappings()]
    assert len(rows) == 1, rows
    return rows[0]


def link_rows(engine) -> list:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.link).order_by(t.link.c.created_at)).mappings()]


def created(number: str, invoice_id: str, status: str = "DRAFT", *, currency: str = "USD",
            value: str = "56.00") -> dict:
    """PayPal's create answer in its full shape (the `return=representation` form)."""
    return {
        "id": invoice_id, "status": status,
        "detail": {"invoice_number": number, "currency_code": currency,
                   "metadata": {"create_time": "2026-10-26T10:00:00Z"}},
        "amount": {"currency_code": currency, "value": value},
        "links": [{"href": f"https://{HOST}/v2/invoicing/invoices/{invoice_id}", "rel": "self", "method": "GET"},
                  {"href": f"https://{HOST}/v2/invoicing/invoices/{invoice_id}/send", "rel": "send",
                   "method": "POST"}],
    }


def sent(code: str) -> dict:
    """PayPal's send answer: the invoice's payer link."""
    return {"href": f"https://www.paypal.com/invoice/p/#{code}", "rel": "payer-view", "method": "GET"}


def invoice(number: str, invoice_id: str, status: str, *, paid: str | None = None, payment_id: str | None = None,
            day: str = "2026-10-26", view: str | None = "default", currency: str = "USD") -> dict:
    """PayPal's invoice read in its shape: a paid one holds its payment."""
    meta = {"create_time": "2026-10-26T10:00:00Z"}
    if view is not None:
        meta["recipient_view_url"] = (f"https://www.paypal.com/invoice/p/#{invoice_id}" if view == "default"
                                      else view)
    doc = {"id": invoice_id, "status": status,
           "detail": {"invoice_number": number, "invoice_date": "2026-10-26", "currency_code": currency,
                      "metadata": meta},
           "amount": {"currency_code": currency, "value": paid or "56.00"},
           "links": [{"href": f"https://{HOST}/v2/invoicing/invoices/{invoice_id}", "rel": "self",
                      "method": "GET"}]}
    if paid is not None:
        doc["due_amount"] = {"currency_code": currency, "value": "0.00"}
        doc["payments"] = {"paid_amount": {"currency_code": currency, "value": paid},
                           "transactions": [{"type": "PAYPAL", "payment_id": payment_id, "payment_date": day,
                                             "method": "PAYPAL",
                                             "amount": {"currency_code": currency, "value": paid}}]}
    return doc


def transactions(payment_id: str, fee: str | None, value: str = "56.00", currency: str = "USD") -> dict:
    """PayPal's transaction search answer for one payment; no fee field when PayPal took none."""
    info = {"transaction_id": payment_id, "transaction_status": "S",
            "transaction_amount": {"currency_code": currency, "value": value}}
    if fee is not None:
        info["fee_amount"] = {"currency_code": currency, "value": fee}
    return {"transaction_details": [{"transaction_info": info}], "total_items": 1, "total_pages": 1}


def no_transactions() -> dict:
    return {"transaction_details": [], "total_items": 0, "total_pages": 0}


def searched(*found: tuple[str, str, str]) -> dict:
    """PayPal's invoice search answer: (number, id, status) for each invoice found."""
    return {"items": [{"id": invoice_id, "status": status, "detail": {"invoice_number": number}}
                      for number, invoice_id, status in found],
            "total_items": len(found), "total_pages": 1 if found else 0}
