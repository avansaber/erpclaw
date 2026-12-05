"""PayPal reads: a paid invoice and its fee, live, cancelled and draft invoices as link updates, a link whose create
had no answer found by its number, and the refusals."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal, company_ctx

import paypal_support as ps
from paypal_support import planted, replies  # noqa: F401  (fixtures)

from erpclaw_payments import paypal_reads as PR
from erpclaw_payments.findings import Finding, Watch


def _read(engine, links):
    watch = Watch(invoices=tuple(n for n, _, _ in links), charges=(), links=tuple(links))
    with engine.connect() as conn:
        return PR.read(company_ctx(conn), "invoices", "1792972800", 1792972800, watch)


def _live_link(engine, replies, number, invoice_id, key):
    """A made PayPal link, from recorded create and send answers."""
    replies.write(f"POST-v2-invoicing-invoices-{number}-n1.json", ps.created(number, invoice_id))
    replies.write(f"POST-v2-invoicing-invoices-{invoice_id}-send-n1.json", ps.sent(invoice_id))
    assert ps.make_link(engine, number, key)["state"] == "made"


def test_one_resource_and_a_page_with_no_links(engine, replies):
    assert PR.RESOURCES == ("invoices",)
    page = _read(engine, [])
    assert page.findings == () and page.link_updates == ()
    assert page.seen == {"invoices": 0, "transaction_searches": 0}
    assert (page.cursor, page.balance) == ("1792972800", None)
    with pytest.raises(ValueError):
        with engine.connect() as conn:
            PR.read(company_ctx(conn), "payouts", "0", 0, Watch(invoices=(), charges=()))


def test_paid_invoice_gives_its_finding_and_fee(engine, replies):
    number = ps.make_invoice(engine)
    _live_link(engine, replies, number, "INV2-OWN-0101", "paid")
    replies.write("GET-v2-invoicing-invoices-INV2-OWN-0101-n1.json",
                  ps.invoice(number, "INV2-OWN-0101", "PAID", paid="56.00", payment_id="8REOWN0000000101"))
    replies.write("GET-v1-reporting-transactions-txn-8REOWN0000000101-n1.json",
                  ps.transactions("8REOWN0000000101", "-1.93"))
    page = _read(engine, [(number, "INV2-OWN-0101", "made")])
    assert page.findings == (Finding(
        kind="paid", object_id="INV2-OWN-0101", charge_id="8REOWN0000000101", invoice=number, currency="USD",
        amount=Decimal("56.00"), fee=Decimal("1.93"), occurred_on=date(2026, 10, 26), arrival_on=None),)
    assert str(page.findings[0].fee) == "1.93" and str(page.findings[0].amount) == "56.00"
    assert page.seen == {"invoices": 1, "transaction_searches": 1}
    assert page.balance is None
    assert page.link_updates == ({"provider_link_id": "INV2-OWN-0101", "active": True,
                                  "url": "https://www.paypal.com/invoice/p/#INV2-OWN-0101", "invoice": number,
                                  "key": "erpclaw-paid", "paid": True},)


def test_fee_search_asks_for_one_payment_around_its_day(engine, planted):
    planted.answers((200, ps.invoice("INV-OWN-1", "INV2-OWN-0102", "PAID", paid="56.00",
                                     payment_id="8REOWN0000000102", day="2026-10-20")),
                    (200, ps.transactions("8REOWN0000000102", None)))
    page = _read(engine, [("INV-OWN-1", "INV2-OWN-0102", "made")])
    assert page.findings[0].fee == Decimal("0.00")
    read_call, search_call = planted.data_calls()
    assert (read_call.method, read_call.url) == ("GET", f"https://{ps.HOST}/v2/invoicing/invoices/INV2-OWN-0102")
    assert search_call.method == "GET"
    assert search_call.url == (
        f"https://{ps.HOST}/v1/reporting/transactions?transaction_id=8REOWN0000000102"
        "&start_date=2026-10-19T00%3A00%3A00Z&end_date=2026-10-21T23%3A59%3A59Z&fields=transaction_info")


def test_payment_not_listed_yet_waits_for_the_next_check(engine, planted):
    planted.answers((200, ps.invoice("INV-OWN-2", "INV2-OWN-0103", "PAID", paid="56.00",
                                     payment_id="8REOWN0000000103")),
                    (200, ps.no_transactions()))
    page = _read(engine, [("INV-OWN-2", "INV2-OWN-0103", "made")])
    assert page.findings == ()
    assert page.seen == {"invoices": 1, "transaction_searches": 1}


def test_marked_paid_by_hand_is_staged_with_no_fee(engine, planted):
    planted.answers((200, ps.invoice("INV-OWN-3", "INV2-OWN-0104", "MARKED_AS_PAID", paid="56.00",
                                     payment_id="EXTR-OWN0104")),
                    (200, ps.no_transactions()))
    page = _read(engine, [("INV-OWN-3", "INV2-OWN-0104", "made")])
    assert [(f.kind, f.invoice, f.amount, f.fee) for f in page.findings] == [
        ("paid", "INV-OWN-3", Decimal("56.00"), None)]


@pytest.mark.parametrize("status", ["SENT", "UNPAID", "PARTIALLY_PAID", "SCHEDULED"])
def test_live_invoice_gives_an_active_update(engine, planted, status):
    view = "https://www.paypal.com/invoice/p/#INV2-OWN-0105"
    planted.answers((200, ps.invoice("INV-OWN-4", "INV2-OWN-0105", status, view=view)))
    page = _read(engine, [("INV-OWN-4", "INV2-OWN-0105", "unknown")])
    assert page.findings == ()
    assert page.link_updates == ({"provider_link_id": "INV2-OWN-0105", "active": True, "url": view,
                                  "invoice": "INV-OWN-4", "key": None, "paid": False},)
    assert page.seen == {"invoices": 1, "transaction_searches": 0}


def test_cancelled_invoice_gives_an_inactive_update(engine, planted):
    planted.answers((200, ps.invoice("INV-OWN-5", "INV2-OWN-0106", "CANCELLED")))
    page = _read(engine, [("INV-OWN-5", "INV2-OWN-0106", "off")])
    assert [(u["provider_link_id"], u["active"]) for u in page.link_updates] == [("INV2-OWN-0106", False)]


def test_paid_invoice_of_a_link_switched_off_confirms_the_switch_off(engine, planted):
    planted.answers((200, ps.invoice("INV-OWN-6", "INV2-OWN-0107", "PAID", paid="56.00",
                                     payment_id="8REOWN0000000107")),
                    (200, ps.transactions("8REOWN0000000107", "-1.93")))
    page = _read(engine, [("INV-OWN-6", "INV2-OWN-0107", "off")])
    assert [f.kind for f in page.findings] == ["paid"]
    assert [(u["active"], u["paid"]) for u in page.link_updates] == [(False, True)]


def test_draft_of_a_switched_off_link_is_not_sent(engine, planted):
    planted.answers((200, ps.invoice("INV-OWN-7", "INV2-OWN-0108", "DRAFT", view=None)))
    page = _read(engine, [("INV-OWN-7", "INV2-OWN-0108", "off")])
    assert [(u["provider_link_id"], u["active"]) for u in page.link_updates] == [("INV2-OWN-0108", False)]
    assert len(planted.data_calls()) == 1


def test_draft_of_a_live_link_is_sent_now(engine, replies):
    number = ps.make_invoice(engine)
    replies.write(f"POST-v2-invoicing-invoices-{number}-n1.json", ps.created(number, "INV2-OWN-0109"))
    assert ps.make_link(engine, number, "draft")["state"] == "unknown"
    replies.write("GET-v2-invoicing-invoices-INV2-OWN-0109-n1.json",
                  ps.invoice(number, "INV2-OWN-0109", "DRAFT", view=None))
    # The unanswered send at the create was this path's first call, so the read's send is its second.
    replies.write("POST-v2-invoicing-invoices-INV2-OWN-0109-send-n2.json", ps.sent("INV2-OWN-0109"))
    page = _read(engine, [(number, "INV2-OWN-0109", "unknown")])
    assert page.link_updates == ({"provider_link_id": "INV2-OWN-0109", "active": True,
                                  "url": "https://www.paypal.com/invoice/p/#INV2-OWN-0109", "invoice": number,
                                  "key": "erpclaw-draft", "paid": False},)


def test_draft_send_carries_the_approved_request_id(engine, planted):
    number = ps.make_invoice(engine)
    planted.answers((201, ps.created(number, "INV2-OWN-0110")), (500, b""))
    assert ps.make_link(engine, number, "resent")["state"] == "unknown"
    planted.answers((200, ps.invoice(number, "INV2-OWN-0110", "DRAFT", view=None)),
                    (200, ps.sent("INV2-OWN-0110")))
    page = _read(engine, [(number, "INV2-OWN-0110", "unknown")])
    send_call = planted.data_calls()[-1]
    assert send_call.url == f"https://{ps.HOST}/v2/invoicing/invoices/INV2-OWN-0110/send"
    assert ps.header(send_call, "PayPal-Request-Id") == "erpclaw-resent-send"
    assert [u["active"] for u in page.link_updates] == [True]


def test_create_unanswered_then_the_search_finds_it(engine, replies):
    number = ps.make_invoice(engine)
    assert ps.make_link(engine, number, "found")["state"] == "unknown"
    replies.write(f"POST-v2-invoicing-search-invoices-{number}-n1.json",
                  ps.searched((number, "INV2-OWN-0111", "SENT")))
    replies.write("GET-v2-invoicing-invoices-INV2-OWN-0111-n1.json",
                  ps.invoice(number, "INV2-OWN-0111", "SENT"))
    page = _read(engine, [(number, None, "unknown")])
    assert page.link_updates == ({"provider_link_id": "INV2-OWN-0111", "active": True,
                                  "url": "https://www.paypal.com/invoice/p/#INV2-OWN-0111", "invoice": number,
                                  "key": "erpclaw-found", "paid": False},)
    assert page.seen == {"invoices": 1, "transaction_searches": 0}


def test_search_body_names_the_invoice(engine, planted):
    planted.answers((200, ps.searched()))
    _read(engine, [("INV-OWN-8", None, "unknown")])
    (search_call,) = planted.data_calls()
    assert (search_call.method, search_call.url) == (
        "POST", f"https://{ps.HOST}/v2/invoicing/search-invoices?page_size=2")
    assert ps.body_of(search_call) == {"invoice_number": "INV-OWN-8"}


def test_search_that_finds_none_gives_an_inactive_update(engine, replies):
    number = ps.make_invoice(engine)
    ps.make_link(engine, number, "gone")
    replies.write(f"POST-v2-invoicing-search-invoices-{number}-n1.json", ps.searched())
    page = _read(engine, [(number, None, "unknown")])
    assert page.link_updates == ({"provider_link_id": None, "active": False, "url": "", "invoice": number,
                                  "key": "erpclaw-gone", "paid": False},)
    assert page.seen == {"invoices": 0, "transaction_searches": 0}


def test_search_unanswered_or_twice_found_leaves_the_link(engine, replies):
    number = ps.make_invoice(engine)
    ps.make_link(engine, number, "unchanged")
    page = _read(engine, [(number, None, "unknown")])
    assert page.link_updates == () and page.findings == ()
    replies.write(f"POST-v2-invoicing-search-invoices-{number}-n2.json",
                  ps.searched((number, "INV2-OWN-0112", "SENT"), (number, "INV2-OWN-0113", "SENT")))
    page = _read(engine, [(number, None, "unknown")])
    assert page.link_updates == () and page.seen["invoices"] == 0


def test_invoice_gone_gives_an_inactive_update(engine, planted):
    planted.answers((404, {"name": "RESOURCE_NOT_FOUND"}))
    page = _read(engine, [("INV-OWN-9", "INV2-OWN-0114", "unknown")])
    assert [(u["provider_link_id"], u["active"]) for u in page.link_updates] == [("INV2-OWN-0114", False)]


@pytest.mark.parametrize("status,code", [(401, "key_refused"), (403, "key_refused"), (429, "rate_limited"),
                                         (400, "provider_refused")])
def test_read_refusals(engine, planted, status, code):
    marker = "provider-text-never-shown"
    planted.answers((status, {"name": "REFUSED", "message": marker}))
    with pytest.raises(Refusal) as caught:
        _read(engine, [("INV-OWN-10", "INV2-OWN-0115", "made")])
    assert caught.value.code == code
    assert marker not in str(caught.value)


def test_token_refused_refuses_the_read(engine, planted):
    planted.token = (401, {"error": "invalid_client", "error_description": ps.CLIENT_SECRET})
    with pytest.raises(Refusal) as caught:
        _read(engine, [("INV-OWN-11", "INV2-OWN-0116", "made")])
    assert caught.value.code == "key_refused"
    assert ps.CLIENT_SECRET not in str(caught.value)
    assert planted.data_calls() == []


def test_unreadable_paid_invoice_is_a_bad_answer(engine, planted):
    broken = ps.invoice("INV-OWN-12", "INV2-OWN-0117", "PAID", paid="56.00", payment_id="8REOWN0000000117")
    broken["payments"]["paid_amount"]["value"] = "fifty-six"
    planted.answers((200, broken))
    with pytest.raises(Refusal) as caught:
        _read(engine, [("INV-OWN-12", "INV2-OWN-0117", "made")])
    assert caught.value.code == "provider_answer_bad"


def test_reads_write_nothing(engine, replies):
    number = ps.make_invoice(engine)
    _live_link(engine, replies, number, "INV2-OWN-0118", "still")
    replies.write("GET-v2-invoicing-invoices-INV2-OWN-0118-n1.json",
                  ps.invoice(number, "INV2-OWN-0118", "PAID", paid="56.00", payment_id="8REOWN0000000118"))
    replies.write("GET-v1-reporting-transactions-txn-8REOWN0000000118-n1.json",
                  ps.transactions("8REOWN0000000118", "-1.93"))
    before = ps.link_rows(engine)
    page = _read(engine, [(number, "INV2-OWN-0118", "made")])
    assert len(page.findings) == 1
    assert ps.link_rows(engine) == before
