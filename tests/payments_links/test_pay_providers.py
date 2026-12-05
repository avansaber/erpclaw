"""The online payment providers: their order and titles, which are here, their hosts, the switch-off answer
rule, and Stripe's link list read page by page."""
from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal, company_ctx
from erpclaw_payments import providers, stripe_links

from pay_links_support import play, stripe, switch_on_payments  # noqa: F401


def test_the_providers_in_order_with_their_titles():
    assert providers.PROVIDERS == ("stripe", "paypal")
    assert [providers.title(p) for p in providers.PROVIDERS] == ["Stripe", "PayPal"]


def test_a_provider_is_here_when_the_package_holds_its_links_module(monkeypatch):
    assert providers.available("stripe") is True
    assert providers.links_module("stripe") is stripe_links
    monkeypatch.delitem(providers.PROVIDER_MODULES, "stripe")
    assert providers.available("stripe") is False
    with pytest.raises(ValueError):
        providers.available("square")


def test_the_reads_module_is_found_by_its_name():
    assert providers.reads_module("stripe").__name__ == "erpclaw_payments.stripe_reads"


def test_paypal_takes_its_test_host_only_when_its_setting_says_so(engine):
    switch_on_payments(engine)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert providers.host(ctx, "stripe") == "api.stripe.com"
        assert providers.host(ctx, "paypal") == "api-m.paypal.com"  # not set up yet: the live host
    play(engine, "set_up_payments", {"paypal_sandbox": True})
    with engine.connect() as conn:
        assert providers.host(company_ctx(conn), "paypal") == "api-m.sandbox.paypal.com"
    play(engine, "set_up_payments", {"paypal_sandbox": False})
    with engine.connect() as conn:
        assert providers.host(company_ctx(conn), "paypal") == "api-m.paypal.com"


@pytest.mark.parametrize("status, confirmed", [(200, True), (204, True), (404, True), (400, False),
                                               (401, False), (403, False), (429, False), (500, False)])
def test_a_switch_off_is_confirmed_by_a_2xx_or_a_404(status, confirmed):
    assert providers.switch_off_confirmed(status) is confirmed


def _link(link_id, invoice, active=True):
    return {"id": link_id, "object": "payment_link", "active": active, "url": f"https://buy.stripe.com/{link_id}",
            "metadata": {"erpclaw_invoice": invoice, "erpclaw_key": f"erpclaw-key-{link_id}"}}


def test_the_link_list_reads_every_page_as_link_updates(engine, stripe):
    switch_on_payments(engine)
    stripe.answer((200, {"object": "list", "data": [_link("plink_a", "INV-2026-00001"), _link("plink_b", None)],
                         "has_more": True}),
                  (200, {"object": "list", "data": [_link("plink_c", "INV-2026-00003", active=False)],
                         "has_more": False}))
    with engine.connect() as conn:
        updates = stripe_links.find_links(company_ctx(conn))
    assert stripe.calls() == [("GET", "/v1/payment_links?limit=100"),
                              ("GET", "/v1/payment_links?limit=100&starting_after=plink_b")]
    assert stripe.header(0, "Idempotency-Key") is None
    assert updates == [
        {"provider_link_id": "plink_a", "active": True, "url": "https://buy.stripe.com/plink_a",
         "invoice": "INV-2026-00001", "key": "erpclaw-key-plink_a", "paid": False},
        {"provider_link_id": "plink_b", "active": True, "url": "https://buy.stripe.com/plink_b",
         "invoice": None, "key": "erpclaw-key-plink_b", "paid": False},
        {"provider_link_id": "plink_c", "active": False, "url": "https://buy.stripe.com/plink_c",
         "invoice": "INV-2026-00003", "key": "erpclaw-key-plink_c", "paid": False},
    ]


def test_the_link_list_refuses_a_refused_key_and_no_answer(engine, stripe):
    switch_on_payments(engine)
    stripe.answer((401, {"error": {"message": "rk_live_words"}}))
    with engine.connect() as conn:
        with pytest.raises(Refusal) as refused:
            stripe_links.find_links(company_ctx(conn))
        assert refused.value.code == "key_refused" and "rk_live" not in str(refused.value)
        with pytest.raises(Refusal) as unanswered:
            stripe_links.find_links(company_ctx(conn))
        assert unanswered.value.code == "outside_unavailable"


def test_a_switch_off_with_no_row_uses_the_link_id_for_its_key(engine, stripe):
    switch_on_payments(engine)
    stripe.answer((200, {"id": "plink_z", "active": False}))
    with engine.connect() as conn:
        assert stripe_links.switch_off(company_ctx(conn), "plink_z") is True
    assert stripe.header(0, "Idempotency-Key") == "plink_z-off"
