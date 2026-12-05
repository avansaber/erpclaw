"""The pay link card for the checks that walk every write: it moves no money."""
from __future__ import annotations


def make_pay_link(request, engine):
    """Payments switched on, a new open invoice, and Stripe answering with a made link at the keyed transport."""
    import json

    from erpclaw_core import connector_call, connector_keys, door
    from erpclaw_core.secrets import SecretValue

    owner = door.person(engine)
    for action, fields in (("switch_on_plugin", {"plugin": "payments"}),
                           ("create_invoice", {"customer": "Hooli",
                                               "items": [{"item": "Copper Wire", "quantity": "2"}]})):
        card = door.act(engine, action, fields, owner)
        if card["kind"] == "card":
            done = door.approve(engine, card["card_id"], card["digest"], owner)
            assert done["kind"] == "posted", done
    number = done["data"]["number"]
    answer = json.dumps({"id": "plink_scenario", "url": "https://buy.stripe.com/test_scenario"}).encode()
    monkeypatch = request.getfixturevalue("monkeypatch")
    monkeypatch.setattr(connector_call, "_send_keyed", lambda keyed: (200, answer))
    monkeypatch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR", raising=False)
    connector_keys.install({("payments", "stripe_restricted_key"): SecretValue("rk_test_scenario")})
    request.addfinalizer(connector_keys.clear)
    return ({"invoice": number, "provider": "stripe"}, f"Make a Stripe pay link for {number}.")


NO_MONEY_SCENARIOS = {"make_pay_link": make_pay_link}
