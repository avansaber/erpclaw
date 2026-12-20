"""One page lists every card that waits.

`waiting_json` builds the payload (mine, others, done) and `waiting_page`
renders it. No route, no cookie: the page calls both.
"""
from __future__ import annotations

import json

from sqlalchemy import select

from erpclaw_books_server import waiting as waiting_mod
from erpclaw_core import administration, door
from erpclaw_core import models as m
import pytest

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}


def _owner(engine):
    return door.person(engine)


def _second(engine, name="Ana", permissions=("view", "draft", "approve", "post")):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, name, list(permissions), [cid])
    return door.person(engine, name)


def _own(state, title, prepared_at, link, **extra):
    card = {"state": state, "action": "create_invoice",
            "fields": {"customer": "Acme Corporation"},
            "title": title, "currency": "USD", "business_date": "2026-11-15",
            "rows": [{"label": "Company", "value": "Stark Manufacturing", "amounts": []},
                     {"label": "Total", "value": "56.00 USD", "amounts": ["56.00"]}],
            "books": [{"text": "Accounts Receivable (Acme Corporation) +56.00",
                       "amount": "56.00"}],
            "warnings": [], "filled_in": [],
            "footer": "Valid 10 minutes. Rechecked before saving.",
            "prepared_by": "owner", "prepared_at": prepared_at,
            "approvable": True, "replaces": False, "expires_in_sec": 571,
            "link": link}
    card.update(extra)
    return card


def _invoice_cards(engine):
    owner = _owner(engine)
    ana = _second(engine)
    owner_card = door.act(engine, "create_invoice", dict(INVOICE), owner)
    ana_card = door.act(engine, "create_invoice", dict(INVOICE), ana)
    assert owner_card["kind"] == "card" and ana_card["kind"] == "card"
    return owner, ana, owner_card, ana_card


@pytest.mark.postgres_only("roles and grants")
def test_others_holds_the_other_persons_invoice_card(engine):
    owner, ana, owner_card, ana_card = _invoice_cards(engine)
    got = waiting_mod.waiting_json(
        engine, ana, own=[], links={owner_card["card_id"]: "/a/tok-owner"})
    assert set(got) == {"mine", "others", "done"}
    assert len(got["others"]) == 1
    other = got["others"][0]
    assert other["title"] == owner_card["title"]
    assert "invoice" in other["title"].lower()
    assert other["state"] == "waits"
    assert other["link"] == "/a/tok-owner"
    assert "card_id" not in other and "digest" not in other
    assert other["prepared_by"] == "owner"

    back = waiting_mod.waiting_json(
        engine, owner, own=[], links={ana_card["card_id"]: "/a/tok-ana"})
    assert len(back["others"]) == 1
    assert back["others"][0]["link"] == "/a/tok-ana"
    assert back["others"][0]["prepared_by"] == "Ana"
    assert back["others"][0]["title"] == ana_card["title"]
    assert "card_id" not in back["others"][0] and "digest" not in back["others"][0]


def test_mine_and_done_filter_sort_and_cap(engine):
    owner = _owner(engine)
    own = [_own("waits", "older wait", "2026-11-15T10:42:07Z", "/a/tok-w1"),
           _own("waits", "newer wait", "2026-11-15T10:42:09Z", "/a/tok-w2")]
    for minute in range(12):
        own.append(_own("posted", f"done {minute:02d}",
                        f"2026-11-15T10:{minute:02d}:00Z", f"/a/tok-d{minute}"))
    own.reverse()
    got = waiting_mod.waiting_json(engine, owner, own=own, links={})
    assert [c["title"] for c in got["mine"]] == ["newer wait", "older wait"]
    assert len(got["done"]) == 10
    assert [c["title"] for c in got["done"]] == [f"done {m:02d}" for m in range(11, 1, -1)]
    assert got["others"] == []


def test_page_shows_both_waiting_cards_with_buttons(engine):
    mine = _own("waits", "Create and submit a sales invoice",
                "2026-11-15T10:42:07Z", "/a/tok-mine", prepared_by="owner")
    other = _own("waits", "Add a customer", "2026-11-15T10:42:09Z",
                 "/a/tok-other", prepared_by="Ana")
    page = waiting_mod.waiting_page({"mine": [mine], "others": [other], "done": []},
                                    "csrf-123", "owner")
    assert "Waiting for your OK" in page
    assert "Create and submit a sales invoice" in page
    assert "Add a customer" in page
    assert page.count("Yes, go ahead") == 2
    assert page.count("Change something") == 2
    assert ">No</button>" in page
    assert "Prepared by Ana." in page
    assert "Prepared by owner." not in page
    assert "Do you want to go ahead?" in page
    assert "Done today" in page
    assert "Signed in as owner" in page
    assert "/api/sign-out" in page
    for token in ("tok-mine", "tok-other"):
        assert f"/api/cards/{token}/yes" in page
        assert f"/api/cards/{token}/no" in page
        assert f"/api/cards/{token}/change" in page
    assert page.count('name="csrf" value="csrf-123"') == 7
    assert "/api/waiting" in page and "3000" in page
    assert "Nothing waits for you." not in page


def test_page_with_nothing_waiting(engine):
    page = waiting_mod.waiting_page({"mine": [], "others": [], "done": []}, "c", "owner")
    assert "Nothing waits for you." in page
    assert "Waiting for your OK" in page
    assert "Done today" in page


def test_no_card_id_or_digest_in_payload_or_page(engine):
    owner = _owner(engine)
    own = [_own("waits", "a wait", "2026-11-15T10:42:07Z", "/a/tok-w",
                card_id="c" * 32, digest="d" * 64),
           _own("posted", "a done", "2026-11-15T10:42:08Z", "/a/tok-d",
                card_id="e" * 32, digest="f" * 64)]
    got = waiting_mod.waiting_json(engine, owner, own=own, links={})
    blob = json.dumps(got)
    assert "card_id" not in blob and "digest" not in blob
    assert "c" * 32 not in blob and "d" * 64 not in blob
    page = waiting_mod.waiting_page(got, "c", "owner")
    assert "card_id" not in page and "digest" not in page
    assert "c" * 32 not in page and "d" * 64 not in page
    assert "a done \u2014 Done (2026-11-15T10:42:08Z)" in page


@pytest.mark.postgres_only("roles and grants")
def test_others_card_has_buttons_not_a_pointer(engine):
    owner, ana, owner_card, _ana_card = _invoice_cards(engine)
    got = waiting_mod.waiting_json(
        engine, ana, own=[], links={owner_card["card_id"]: "/a/tok-owner"})
    page = waiting_mod.waiting_page(got, "c", "Ana")
    assert "Yes, go ahead" in page
    assert "Prepared by owner." in page
    assert "Answer it on its own page." not in page
    assert "/api/cards/tok-owner/yes" in page


@pytest.mark.postgres_only("roles and grants")
def test_person_without_approve_right_sees_no_others(engine):
    owner = _owner(engine)
    priya = _second(engine, "Priya", ("view", "draft"))
    card = door.act(engine, "create_invoice", dict(INVOICE), owner)
    got = waiting_mod.waiting_json(engine, priya, own=[],
                                   links={card["card_id"]: "/a/tok-x"})
    assert got["others"] == []


@pytest.mark.postgres_only("roles and grants")
def test_door_card_without_a_link_is_left_out_and_never_rendered(engine):
    _owner, ana, _owner_card, _ana_card = _invoice_cards(engine)
    got = waiting_mod.waiting_json(engine, ana, own=[], links={})
    assert got["others"] == []

    linkless_mine = _own("waits", "Linkless mine", "2026-11-15T10:42:07Z", "/a/tok-x")
    del linkless_mine["link"]
    linkless_other = _own("waits", "Linkless other", "2026-11-15T10:42:08Z", "/a/tok-y")
    linkless_other["link"] = None
    page = waiting_mod.waiting_page(
        {"mine": [linkless_mine], "others": [linkless_other], "done": []}, "c", "Ana")
    assert "Linkless mine" not in page
    assert "Linkless other" not in page
    assert "Nothing waits for you." in page
