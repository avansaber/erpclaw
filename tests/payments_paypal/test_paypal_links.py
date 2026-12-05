"""PayPal pay links: the card's words, the create and the send, the answers that keep a link unknown, and the
cancel that switches one off."""
from __future__ import annotations

import pytest

from erpclaw_core import door
from erpclaw_core.common import Refusal, company_ctx

import paypal_support as ps
from paypal_support import planted, replies  # noqa: F401  (fixtures)

from erpclaw_payments import paypal_links as PL
from erpclaw_payments import providers as P


def test_paypal_is_an_available_provider():
    assert P.available("paypal") is True
    assert P.links_module("paypal") is PL
    assert P.reads_module("paypal").RESOURCES == ("invoices",)
    assert not hasattr(PL, "find_links")


def test_card_names_what_paypal_gets(engine):
    number = ps.make_invoice(engine)
    owner = door.person(engine)
    card = door.act(engine, "make_pay_link", {"invoice": number, "provider": "paypal"}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert PL.CARD_WORDS == "PayPal gets the customer's name and email, in your own PayPal account."
    assert rows["Provider"] == "PayPal"
    assert rows["Note"] == PL.CARD_WORDS
    assert [row["amounts"] for row in card["rows"] if row["label"] in ("Invoice", "Amount")] == [
        ["56.00"], ["56.00"]]
    assert card["books"] == []


def test_create_then_send_makes_a_live_link(engine, replies):
    number = ps.make_invoice(engine)
    replies.write(f"POST-v2-invoicing-invoices-{number}-n1.json", ps.created(number, "INV2-OWN-0001"))
    replies.write("POST-v2-invoicing-invoices-INV2-OWN-0001-send-n1.json", ps.sent("INV2-OWN-0001"))
    data = ps.make_link(engine, number, "live-1")
    url = "https://www.paypal.com/invoice/p/#INV2-OWN-0001"
    assert data == {"provider": "paypal", "invoice": number, "state": "made", "url": url}
    row = ps.link_row(engine, number)
    assert (row["state"], row["provider_link_id"], row["url"]) == ("made", "INV2-OWN-0001", url)


def test_the_calls_carry_the_invoice_and_the_customer(engine, planted):
    number = ps.make_invoice(engine)
    planted.answers((201, ps.created(number, "INV2-OWN-0002")), (200, ps.sent("INV2-OWN-0002")))
    data = ps.make_link(engine, number, "body-1")
    assert data["state"] == "made"
    token_call, create_call, send_call = planted.calls
    assert token_call.url == f"https://{ps.HOST}{ps.TOKEN_PATH}"
    assert ps.header(token_call, "Authorization").startswith("Basic ")
    assert (create_call.method, create_call.url) == ("POST", f"https://{ps.HOST}/v2/invoicing/invoices")
    assert ps.header(create_call, "Authorization") == f"Bearer {ps.TOKEN}"
    assert ps.header(create_call, "PayPal-Request-Id") == "erpclaw-body-1"
    assert ps.body_of(create_call) == {
        "detail": {"invoice_number": number, "currency_code": "USD"},
        "primary_recipients": [{"billing_info": {"business_name": "Hooli",
                                                 "email_address": "payables@hooli.example"}}],
        "items": [{"name": f"Invoice {number}", "quantity": "1",
                   "unit_amount": {"currency_code": "USD", "value": "56.00"}}],
    }
    assert (send_call.method, send_call.url) == (
        "POST", f"https://{ps.HOST}/v2/invoicing/invoices/INV2-OWN-0002/send")
    assert ps.header(send_call, "PayPal-Request-Id") == "erpclaw-body-1-send"
    assert ps.body_of(send_call) == {"send_to_recipient": False, "send_to_invoicer": False}


def test_id_from_the_self_link_of_a_short_answer(engine, planted):
    number = ps.make_invoice(engine)
    short = {"href": f"https://{ps.HOST}/v2/invoicing/invoices/INV2-OWN-0003", "rel": "self", "method": "GET"}
    planted.answers((201, short), (200, ps.sent("INV2-OWN-0003")))
    data = ps.make_link(engine, number, "short-1")
    assert data["state"] == "made"
    assert ps.link_row(engine, number)["provider_link_id"] == "INV2-OWN-0003"
    assert planted.data_calls()[1].url.endswith("/v2/invoicing/invoices/INV2-OWN-0003/send")


def test_send_unanswered_keeps_the_id_unknown(engine, replies):
    number = ps.make_invoice(engine)
    replies.write(f"POST-v2-invoicing-invoices-{number}-n1.json", ps.created(number, "INV2-OWN-0004"))
    data = ps.make_link(engine, number, "lost-send-1")
    assert data == {"provider": "paypal", "invoice": number, "state": "unknown", "url": ""}
    row = ps.link_row(engine, number)
    assert (row["state"], row["provider_link_id"], row["url"]) == ("unknown", "INV2-OWN-0004", None)


def test_send_answer_without_a_payer_link_stays_unknown(engine, replies):
    number = ps.make_invoice(engine)
    replies.write(f"POST-v2-invoicing-invoices-{number}-n1.json", ps.created(number, "INV2-OWN-0005"))
    replies.write("POST-v2-invoicing-invoices-INV2-OWN-0005-send-n1.json",
                  {"href": f"https://{ps.HOST}/v2/invoicing/invoices/INV2-OWN-0005", "rel": "self",
                   "method": "GET"})
    data = ps.make_link(engine, number, "self-only-1")
    assert (data["state"], data["url"]) == ("unknown", "")
    assert ps.link_row(engine, number)["provider_link_id"] == "INV2-OWN-0005"


def test_send_refused_keeps_the_id_unknown(engine, planted):
    number = ps.make_invoice(engine)
    planted.answers((201, ps.created(number, "INV2-OWN-0006")), (422, {"name": "UNPROCESSABLE_ENTITY"}))
    data = ps.make_link(engine, number, "send-refused-1")
    assert data["state"] == "unknown"
    assert ps.link_row(engine, number)["provider_link_id"] == "INV2-OWN-0006"


def test_create_unanswered_commits_unknown_with_no_id(engine, replies):
    number = ps.make_invoice(engine)
    data = ps.make_link(engine, number, "lost-create-1")
    assert data == {"provider": "paypal", "invoice": number, "state": "unknown", "url": ""}
    row = ps.link_row(engine, number)
    assert (row["state"], row["provider_link_id"]) == ("unknown", None)


@pytest.mark.parametrize("status,code", [(401, "key_refused"), (403, "key_refused"), (429, "rate_limited"),
                                         (400, "provider_refused"), (422, "provider_refused")])
def test_create_refusals_save_nothing(engine, planted, status, code):
    number = ps.make_invoice(engine)
    marker = "provider-text-never-shown"
    planted.answers((status, {"name": "REFUSED", "message": marker}))
    with pytest.raises(Refusal) as caught:
        ps.make_link(engine, number, f"refused-{status}")
    assert caught.value.code == code
    assert marker not in str(caught.value)
    assert ps.CLIENT_SECRET not in str(caught.value) and ps.TOKEN not in str(caught.value)
    assert [r for r in ps.link_rows(engine) if r["invoice_number"] == number] == []
    assert len(planted.data_calls()) == 1


def test_sandbox_setting_sends_to_the_sandbox_host(engine, planted):
    ps.switch_on(engine)
    ps.post(engine, "set_up_payments", {"paypal_sandbox": True})
    number = ps.make_invoice(engine)
    planted.answers((201, ps.created(number, "INV2-OWN-0007")), (200, ps.sent("INV2-OWN-0007")))
    assert ps.make_link(engine, number, "sandbox-1")["state"] == "made"
    assert [c.url.split("/")[2] for c in planted.calls] == [ps.SANDBOX] * 3


def _cancel(engine, number) -> dict:
    """Cancel the invoice by its card, which switches its pay link off; the card's rows by label."""
    owner = door.person(engine)
    card = door.act(engine, "cancel_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return {row["label"]: row["value"] for row in card["rows"]}


@pytest.mark.parametrize("status,confirmed", [(200, True), (404, True), (422, False), (401, False)])
def test_cancel_card_cancels_the_paypal_invoice(engine, planted, status, confirmed):
    ps.switch_on(engine)
    number = ps.make_invoice(engine)
    planted.answers((201, ps.created(number, "INV2-OWN-0008")), (200, ps.sent("INV2-OWN-0008")),
                    (status, {"name": "ANSWER", "message": "provider-text-never-shown"}))
    assert ps.make_link(engine, number, "off-1")["state"] == "made"
    rows = _cancel(engine, number)
    assert rows["Pay link"] == f"The PayPal pay link of {number} is switched off by this card."
    cancel = planted.data_calls()[-1]
    assert (cancel.method, cancel.url) == ("POST", f"https://{ps.HOST}/v2/invoicing/invoices/INV2-OWN-0008/cancel")
    assert ps.header(cancel, "PayPal-Request-Id") == "erpclaw-off-1-off"
    assert ps.body_of(cancel) == {"send_to_recipient": False, "send_to_invoicer": False}
    row = ps.link_row(engine, number)
    assert (row["state"], row["off_confirmed"]) == ("off", confirmed)


def test_cancel_without_an_answer_stays_unconfirmed(engine, planted):
    ps.switch_on(engine)
    number = ps.make_invoice(engine)
    planted.answers((201, ps.created(number, "INV2-OWN-0009")), (200, ps.sent("INV2-OWN-0009")),
                    (204, b""))
    ps.make_link(engine, number, "off-2")
    _cancel(engine, number)
    row = ps.link_row(engine, number)
    assert (row["state"], row["off_confirmed"]) == ("off", False)


def test_switch_off_of_an_id_that_is_not_paypal_calls_no_one(engine, planted):
    with engine.connect() as conn:
        assert PL.switch_off(company_ctx(conn), "not/an id") is False
    assert planted.calls == []
