"""The make_pay_link card on books that read recorded replies: the Stripe POST reaches the recorded reply, never
the network, and a POST with no recorded reply leaves the link unknown."""
from __future__ import annotations

from tests.support.outside_replay import write_reply

from pay_links_support import invoice, links, make, stripe, switch_on_payments  # noqa: F401

HOST = "api.stripe.com"
URL = "https://buy.stripe.com/test_recorded"


def _replay_dir(tmp_path, monkeypatch):
    """A folder of recorded replies for these books, named in the environment; it starts with no reply."""
    folder = tmp_path / "replay"
    (folder / HOST).mkdir(parents=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(folder))
    return folder


def test_a_recorded_reply_makes_the_link_with_its_id_and_url(engine, stripe, tmp_path, monkeypatch):
    switch_on_payments(engine)
    number = invoice(engine)
    folder = _replay_dir(tmp_path, monkeypatch)
    write_reply(folder, HOST, "POST", "/v1/payment_links",
                {"id": "plink_recorded", "object": "payment_link", "active": True, "url": URL})
    _, done = make(engine, number)
    assert done["data"] == {"provider": "stripe", "invoice": number, "state": "made", "url": URL}
    assert stripe.requests == []  # the recorded reply answered; nothing went out
    [row] = links(engine)
    assert (row["state"], row["provider_link_id"], row["url"]) == ("made", "plink_recorded", URL)


def test_no_recorded_reply_leaves_the_link_unknown(engine, stripe, tmp_path, monkeypatch):
    switch_on_payments(engine)
    number = invoice(engine)
    _replay_dir(tmp_path, monkeypatch)
    _, done = make(engine, number)
    assert done["data"] == {"provider": "stripe", "invoice": number, "state": "unknown", "url": ""}
    assert "the answer was lost; the next check of payments settles it" in done["text"]
    assert stripe.requests == []
    [row] = links(engine)
    assert (row["state"], row["provider_link_id"], row["url"]) == ("unknown", None, None)
