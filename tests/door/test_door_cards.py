"""The door's card flow: approve, decline, waiting, tools and filled-in lines."""
from __future__ import annotations

import dataclasses
import uuid

import pytest
from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import contracts as contracts_mod
from erpclaw_core import models as m
from erpclaw_core.plugins import REGISTRY

from bookdiff import changes, snapshot
from conftest import IS_SQLITE_RUN, empty_books
from erpclaw_core.common import new_id, now


def _owner(engine):
    return door.person(engine)


def _second(engine, name="amina", permissions=("view", "draft", "approve", "post")):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name=name, kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in permissions:
                conn.execute(m.principal_grant.insert().values(
                    principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, name, list(permissions), [cid])
    return door.person(engine, name)


INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}


def test_invoice_sequence_posts_exactly_the_card_lines(engine):
    owner = _owner(engine)
    card = door.act(engine, "create_invoice", dict(INVOICE), owner)
    assert card["kind"] == "card"
    assert card["approvable"] is True and card["replaces"] is False
    assert card["prepared_by"] == "owner"
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted"
    assert posted["action"] == "create_invoice"
    assert posted["data"]["total"] == "56.00"
    assert posted["data"]["number"].startswith("INV-2026-")
    lines = [line for posting in posted["ledger"] for line in posting["lines"]]
    assert len(posted["ledger"]) == 1 and len(lines) == 2
    by_account = {line["account"]: line for line in lines}
    assert by_account["1200"]["side"] == "debit" and by_account["1200"]["party"] == "Acme Corporation"
    assert by_account["4100"]["side"] == "credit" and by_account["4100"]["party"] is None
    assert by_account["1200"]["amount"] == by_account["4100"]["amount"] == "56.00"
    assert posted["ledger"][0]["voucher_type"] == "sales_invoice"


def test_posted_amounts_equal_the_card_books_with_repeats(engine):
    owner = _owner(engine)
    card = door.act(engine, "create_invoice", dict(INVOICE), owner)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    card_amounts = sorted(entry["amount"] for entry in card["books"] if entry["amount"] is not None)
    ledger_amounts = sorted(line["amount"] for posting in posted["ledger"] for line in posting["lines"])
    assert card_amounts and ledger_amounts == card_amounts


def test_decline_writes_no_business_row_and_ends_the_card(engine):
    owner = _owner(engine)
    card = door.act(engine, "create_invoice", dict(INVOICE), owner)
    before = snapshot(engine)
    declined = door.decline(engine, card["card_id"], owner)
    assert declined == {"kind": "declined", "card_id": card["card_id"],
                        "action": "create_invoice", "text": "Not saved. Nothing changed in your books."}
    got = changes(before, snapshot(engine))
    assert set(got) == {"approval"}
    again = door.approve(engine, card["card_id"], card["digest"], owner)
    assert (again["kind"], again["code"]) == ("refusal", "declined")


def test_wrong_digest_unknown_card_and_missing_approve_right(engine):
    owner = _owner(engine)
    card = door.act(engine, "create_invoice", dict(INVOICE), owner)
    wrong = door.approve(engine, card["card_id"], "0" * 64, owner)
    assert (wrong["kind"], wrong["code"], wrong["action"]) == ("refusal", "digest", "create_invoice")
    missing = door.approve(engine, str(uuid.uuid4()), "0" * 64, owner)
    assert (missing["kind"], missing["code"]) == ("refusal", "no_card")
    clerk = _second(engine, "clerk", ("view", "draft"))
    waiting = door.act(engine, "create_invoice", dict(INVOICE), clerk)
    assert waiting["approvable"] is False
    refused = door.approve(engine, waiting["card_id"], waiting["digest"], clerk)
    if IS_SQLITE_RUN:  # the door refuses a second person before the card's own guard
        assert refused["code"] == "single_person"
    else:
        assert refused["code"] == "forbidden"


def test_second_card_in_one_conversation_replaces_the_first(engine):
    owner = _owner(engine)
    conversation = str(uuid.uuid4())
    first = door.act(engine, "create_invoice", dict(INVOICE), owner, conversation_id=conversation)
    second = door.act(engine, "add_customer", {"name": "Zed Customer"}, owner,
                      conversation_id=conversation)
    assert second["kind"] == "card" and second["replaces"] is True
    ended = door.approve(engine, first["card_id"], first["digest"], owner)
    assert (ended["kind"], ended["code"]) == ("refusal", "superseded")


def test_filled_in_is_empty_until_a_card_carries_the_key(engine, monkeypatch):
    owner = _owner(engine)
    plain = door.act(engine, "add_customer", {"name": "Zed Customer"}, owner)
    assert plain["filled_in"] == []

    @dataclasses.dataclass
    class FilledCard(contracts_mod.Card):
        filled_in: list = dataclasses.field(default_factory=list)

        def as_dict(self):
            out = super().as_dict()
            if self.filled_in:
                out["filled_in"] = self.filled_in
            return out

    contract = REGISTRY.contracts["add_customer"]
    preview = contract.preview

    def fake_preview(ctx, inp):
        shown = preview(ctx, inp)
        card = shown.card
        entry = {"field": "email", "value": "zed@example.com",
                 "why": "only_one", "text": "Zed: only one email on file."}
        return contracts_mod.Preview(
            FilledCard(card.title, list(card.lines), list(card.books), list(card.warnings),
                       card.footer, card.currency, list(card.amounts), filled_in=[entry]),
            shown.state_token)

    monkeypatch.setattr(contract, "preview", fake_preview)
    filled = door.act(engine, "add_customer", {"name": "Zed Customer"}, owner)
    assert filled["filled_in"] == [{"field": "email", "value": "zed@example.com",
                                    "why": "only_one", "text": "Zed: only one email on file."}]


def test_tools_lists_actions_by_right_and_setup_first(monkeypatch):
    from erpclaw_core.setup import create_own_books

    eng = empty_books()
    try:
        create_own_books(eng)
        monkeypatch.delenv("ERPCLAW_TODAY")
        me = door.person(eng)
        names = [t["function"]["name"] for t in door.tools(eng, me)]
        assert names == ["set_up_company"]
    finally:
        eng.dispose()


@pytest.mark.postgres_only("roles and grants")
def test_tools_shape_rights_and_disabled_plugin(engine):
    from erpclaw_core import plugins as plug

    owner = _owner(engine)
    names = [t["function"]["name"] for t in door.tools(engine, owner)]
    assert "consent_hosted_model" not in names
    assert "create_invoice" in names and "get_metric" in names
    metric = next(t for t in door.tools(engine, owner) if t["function"]["name"] == "get_metric")
    enum = metric["function"]["parameters"]["properties"]["metric"]["enum"]
    assert "receivables" in enum and "other" in enum
    viewer = _second(engine, "viewer", ("view",))
    seen = {t["function"]["name"] for t in door.tools(engine, viewer)}
    assert "get_metric" in seen and "create_invoice" not in seen
    with engine.begin() as conn:
        if "manufacturing" in plug.enabled_plugins(conn):
            plug.disable_plugin(conn, "manufacturing")
    assert "mfg_bom_save" not in {t["function"]["name"] for t in door.tools(engine, owner)}


def test_waiting_shows_anothers_card_to_its_approver(engine):
    owner = _owner(engine)
    maker = _second(engine, "maker")
    fields = {"name": "Waiting Customer"}
    card = door.act(engine, "add_customer", dict(fields), maker)
    assert card["kind"] == "card"
    seen = door.waiting(engine, owner)
    assert [c["card_id"] for c in seen] == [card["card_id"]]
    assert seen[0]["prepared_by"] == "maker"
    assert seen[0]["approvable"] is True
    assert seen[0]["fields"] == {"name": "Waiting Customer", "city": None,
                                    "email": None, "new_customer": None, "payment_days": None}
    assert door.waiting(engine, maker) == []
    assert door.waiting(engine, _second(engine, "watcher", ("view",))) == []


def test_posted_keeps_both_names_and_the_approver_on_the_posting(engine):
    owner = _owner(engine)
    maker = _second(engine, "maker")
    card = door.act(engine, "create_invoice", dict(INVOICE), maker)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted"
    assert (posted["prepared_by"], posted["approved_by"]) == ("maker", "owner")
    with engine.connect() as conn:
        makers = conn.execute(select(m.posting.c.created_by).where(
            m.posting.c.seq > posted["ledger"][0]["seq"] - 1)).scalars().all()
    assert makers and set(makers) == {"owner"}
