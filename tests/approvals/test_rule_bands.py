"""Approval rules by amount: a money card at or above a band waits for that band's approver, a higher band's
approver or the owner; below every band, or with no rule, anyone who may approve today still may.

The demo books are in USD. Every step goes through the door. The persons: the owner, a manager (Sam), and two
approvers with a manager's rights (Lisa and Priya). Figures are worked out by hand: a bill of one line of
2,400.00 states 2400.00; an invoice of 400.00 EUR at 1.09 is 436.00 in the books, at 0.90 it is 360.00.
"""
from __future__ import annotations

import json

from sqlalchemy import select

from backup.backup_support import open_target, pg_new  # noqa: F401  (the fixture)
from erpclaw_core import administration, backup as bk, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id, now
from conftest import IS_SQLITE_RUN
from erpclaw_core.db import metadata
from erpclaw_core.plugins import disable_plugin, enable_plugin, enabled_plugins
import pytest

MANAGER = ("view", "draft", "approve", "post", "reverse", "close_period", "export")
SUPPLIER = "Lakeside Paper Supply"


def _person(engine, name: str, rights=MANAGER) -> dict:
    with engine.begin() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name=name, kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in rights:
                conn.execute(m.principal_grant.insert().values(
                    principal_id=pid, company_id=company, permission=perm))
        else:
            administration.add_principal(conn, name, list(rights), [company])
    return door.person(engine, name)


def _people(engine) -> dict:
    return {"owner": door.person(engine), "Sam": _person(engine, "Sam"), "Lisa": _person(engine, "Lisa"),
            "Priya": _person(engine, "Priya")}


def _posted(engine, who: dict, card: dict) -> dict:
    if IS_SQLITE_RUN:  # file books: only the owner approves at the door
        who = door.person(engine)
    out = door.approve(engine, card["card_id"], card["digest"], who)
    assert out["kind"] == "posted", out
    return out


def _card(engine, who: dict, action: str, fields: dict) -> dict:
    out = door.act(engine, action, fields, who)
    assert out["kind"] == "card", out
    return out


def _needs(engine, card_id: str) -> dict | None:
    with engine.connect() as conn:
        raw = conn.execute(select(m.approval.c.card_json).where(m.approval.c.id == card_id)).scalar_one()
    return json.loads(raw).get("needs")


def _rows(card: dict) -> list[list[str]]:
    """The card's rows after the company, as label and value."""
    return [[row["label"], row["value"]] for row in card["rows"]][1:]


def _status(engine, card_id: str) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.approval.c.status).where(m.approval.c.id == card_id)).scalar_one()


def _rule(engine, owner: dict, document: str, from_amount: str, approver: str, applies_to: str | None = None):
    fields = {"document": document, "from_amount": from_amount, "approver": approver}
    if applies_to is not None:
        fields["applies_to"] = applies_to
    return _posted(engine, owner, _card(engine, owner, "set_approval_rule", fields))


def _supplier(engine, owner: dict) -> None:
    _posted(engine, owner, _card(engine, owner, "add_supplier", {"name": SUPPLIER}))


def _bill(engine, who: dict, amount: str, reference: str) -> dict:
    return _card(engine, who, "record_bill", {"supplier": SUPPLIER, "date": "2026-10-16", "reference": reference,
                                              "lines": [{"account": "Electricity", "amount": amount}]})


def _rules(engine, who: dict, **fields) -> dict:
    out = door.act(engine, "list_approval_rules", fields, who)
    assert out["kind"] == "read", out
    return out


def _ids(people: dict, *names: str) -> list[str]:
    return sorted(people[n]["id"] for n in names)


def test_no_rule_keeps_today(engine):
    """Tests 1 and 8: the app is on in test books and lists no rule; with no rule a manager approves a bill of
    2,400.00 and the card states only its amount, as today."""
    people = _people(engine)
    owner, sam = people["owner"], people["Sam"]
    with engine.connect() as conn:
        assert "approvals" in enabled_plugins(conn)
    read = _rules(engine, sam)
    assert read["data"]["rules"] == []
    assert read["text"] == "No approval rule is set, so anyone who may approve a card still may."
    _supplier(engine, owner)
    bill = _bill(engine, sam, "2400.00", "no-rule")
    assert _needs(engine, bill["card_id"]) == {"amount": "2400.00"}
    assert bill["approvable"] is True
    _posted(engine, sam, bill)


def test_bill_over_band_waits_for_named_approver(engine):
    """Tests 2, 3 and 4: rule "record_bill from 1,000.00: Lisa". A bill of 2,400.00 waits for Lisa or the owner:
    the stored card names the group and its words, the waiting list shows it only to them, and Sam's approval
    is refused with the group's words; Lisa approves and it posts; the owner approves another and it posts. A bill of
    650.00 carries no group and Sam approves it. With a second band from 5,000.00 for Priya, Priya, a higher
    band's approver, approves a bill of 2,400.00."""
    people = _people(engine)
    owner, sam, lisa, priya = people["owner"], people["Sam"], people["Lisa"], people["Priya"]
    _supplier(engine, owner)
    set_card = _card(engine, owner, "set_approval_rule",
                     {"document": "record_bill", "from_amount": "1000", "approver": "Lisa"})
    assert set_card["title"] == "Set an approval rule"
    assert _rows(set_card) == [["Document", "record_bill"], ["From", "1,000.00 USD"],
                                             ["Approver", "Lisa"], ["Applies to", "Everyone"],
                                         ["Holds for", "supplier bills, also from drafts and the move-in"]]
    assert set_card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    _posted(engine, owner, set_card)

    big = _bill(engine, sam, "2400.00", "over-band")
    assert "needs" not in big
    assert _needs(engine, big["card_id"]) == {"amount": "2400.00", "approvers": _ids(people, "Lisa", "owner"),
                                              "waits_for": "Lisa (bills from 1,000.00)"}
    assert big["approvable"] is False
    assert big["card_id"] in [c["card_id"] for c in door.waiting(engine, lisa)]
    assert big["card_id"] in [c["card_id"] for c in door.waiting(engine, owner)]
    assert big["card_id"] not in [c["card_id"] for c in door.waiting(engine, priya)]
    refused = door.approve(engine, big["card_id"], big["digest"], sam)
    if IS_SQLITE_RUN:  # the door refuses a second person before the card's own guard
        assert (refused["kind"], refused["code"]) == ("refusal", "single_person")
        refused = door.approve(engine, big["card_id"], big["digest"], priya)
        assert (refused["kind"], refused["code"]) == ("refusal", "single_person")
    else:
        assert (refused["kind"], refused["code"]) == ("refusal", "forbidden")
        assert refused["text"] == "That card waits for Lisa (bills from 1,000.00); nothing was saved."
        refused = door.approve(engine, big["card_id"], big["digest"], priya)
        assert refused["text"] == "That card waits for Lisa (bills from 1,000.00); nothing was saved."
    assert _posted(engine, lisa, big)["approved_by"] == ("owner" if IS_SQLITE_RUN else "Lisa")
    other = _bill(engine, sam, "2400.00", "owner-approves")
    assert _posted(engine, owner, other)["approved_by"] == "owner"

    small = _bill(engine, sam, "650.00", "under-band")
    assert _needs(engine, small["card_id"]) == {"amount": "650.00"}
    assert small["approvable"] is True
    _posted(engine, sam, small)

    _rule(engine, owner, "record_bill", "5000.00", "Priya")
    higher = _bill(engine, sam, "2400.00", "higher-band")
    assert _needs(engine, higher["card_id"])["approvers"] == _ids(people, "Lisa", "Priya", "owner")
    assert _posted(engine, priya, higher)["approved_by"] == ("owner" if IS_SQLITE_RUN else "Priya")
    top = _bill(engine, sam, "6000.00", "top-band")
    assert _needs(engine, top["card_id"]) == {"amount": "6000.00", "approvers": _ids(people, "Priya", "owner"),
                                              "waits_for": "Priya (bills from 5,000.00)"}
    refused = door.approve(engine, top["card_id"], top["digest"], lisa)
    if IS_SQLITE_RUN:
        assert (refused["kind"], refused["code"]) == ("refusal", "single_person")
    else:
        assert refused["text"] == "That card waits for Priya (bills from 5,000.00); nothing was saved."


def test_preparer_rule_wins_and_preparer_left_out(engine):
    """Test 5: a rule for the preparer beats the rule for everyone; the group never names the preparer, and when it
    would leave nobody the card follows today's rule."""
    people = _people(engine)
    owner, sam, lisa, priya = people["owner"], people["Sam"], people["Lisa"], people["Priya"]
    _supplier(engine, owner)
    _rule(engine, owner, "record_bill", "1000.00", "Lisa")
    _rule(engine, owner, "record_bill", "1000.00", "Priya", applies_to="Sam")
    own = _bill(engine, sam, "2400.00", "preparer-rule")
    assert _needs(engine, own["card_id"]) == {"amount": "2400.00", "approvers": _ids(people, "Priya", "owner"),
                                              "waits_for": "Priya (bills from 1,000.00)"}
    refused = door.approve(engine, own["card_id"], own["digest"], lisa)
    if IS_SQLITE_RUN:
        assert (refused["kind"], refused["code"]) == ("refusal", "single_person")
    else:
        assert refused["text"] == "That card waits for Priya (bills from 1,000.00); nothing was saved."
    _posted(engine, priya, own)

    # Lisa prepares a bill in her own band: the group drops her and names whoever is left.
    hers = _bill(engine, lisa, "1500.00", "own-band")
    assert _needs(engine, hers["card_id"]) == {"amount": "1500.00", "approvers": [owner["id"]],
                                               "waits_for": "the owner (bills from 1,000.00)"}
    assert hers["approvable"] is False
    _posted(engine, owner, hers)

    # The owner is the only approver of the top band and prepares a bill in it: nobody is left, so today's rule.
    _rule(engine, owner, "record_bill", "2000.00", "owner")
    mine = _bill(engine, owner, "2400.00", "owner-band")
    assert _needs(engine, mine["card_id"]) == {"amount": "2400.00"}
    assert mine["approvable"] is True
    _posted(engine, owner, mine)


def test_foreign_invoice_banded_by_books_total(engine):
    """Test 6: USD books, rule "create_invoice from 400.00: Lisa". An invoice of 400.00 EUR at 1.09 (436.00 in the
    books) waits for Lisa; at 0.90 (360.00 in the books) it carries no group."""
    people = _people(engine)
    owner, sam, lisa = people["owner"], people["Sam"], people["Lisa"]
    _posted(engine, owner, _card(engine, owner, "add_customer", {"name": "Berlin Dental"}))
    _rule(engine, owner, "create_invoice", "400.00", "Lisa")
    invoice = {"customer": "Berlin Dental", "currency": "EUR",
               "items": [{"item": "Copper Wire", "quantity": "1", "rate": "400.00"}]}
    over = _card(engine, sam, "create_invoice", {**invoice, "rate": "1.09"})
    assert _needs(engine, over["card_id"]) == {"amount": "436.00", "approvers": _ids(people, "Lisa", "owner"),
                                               "waits_for": "Lisa (invoices from 400.00)"}
    _posted(engine, lisa, over)
    under = _card(engine, sam, "create_invoice", {**invoice, "rate": "0.90"})
    assert _needs(engine, under["card_id"]) == {"amount": "360.00"}
    _posted(engine, sam, under)


def test_rule_refusals(engine):
    """Test 7: each refusal of the rule cards with its code, the person match of the core helper, and the rule
    card's right: approved by a manager without administer_users it is refused, by the owner it commits."""
    people = _people(engine)
    owner, sam = people["owner"], people["Sam"]

    def refused(action: str, fields: dict) -> dict:
        out = door.act(engine, action, fields, owner)
        assert out["kind"] == "refusal", out
        return out

    base = {"document": "record_bill", "from_amount": "1000.00", "approver": "Lisa"}
    assert refused("set_approval_rule", {**base, "applies_to": "Lisa"})["code"] == "approver_same"
    assert refused("set_approval_rule", {**base, "document": "add_customer"})["code"] == "bad_document"
    assert refused("set_approval_rule", {**base, "document": "record_bil"})["code"] == "bad_document"
    for amount in ("-5", "1000.001", "ten", ""):
        assert refused("set_approval_rule", {**base, "from_amount": amount})["code"] == "bad_amount", amount
    assert refused("set_approval_rule", {**base, "approver": "Nobody"})["code"] == "approver_unknown"
    unknown = refused("set_approval_rule", {**base, "applies_to": "Nobody"})
    assert (unknown["code"], unknown["field"]) == ("person_unknown", "applies_to")
    assert refused("remove_approval_rule", {"document": "record_bill", "from_amount": "1000.00"})["code"] == "no_rule"

    # The person match: persons with a grant on the company, never a disabled one, choices when two fit.
    _person(engine, "Dana Lee")
    _person(engine, "Dana Li")
    with engine.begin() as conn:
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            conn.execute(m.principal.insert().values(
                id=new_id(), name="Outsider", kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
        else:
            administration.add_principal(conn, "Outsider", ["view"], [])
    both = refused("set_approval_rule", {**base, "approver": "Dana"})
    assert both["code"] == "approver_unknown"
    assert sorted(c["label"] for c in both["choices"]) == ["Dana Lee", "Dana Li"]
    assert refused("set_approval_rule", {**base, "approver": "Outsider"})["code"] == "approver_unknown"
    from erpclaw_core.masters import find_person

    with engine.begin() as conn:
        administration.disable(conn, "Dana Li")
        ctx = company_ctx(conn)
        assert find_person(ctx, "Dana")["name"] == "Dana Lee"
        for said in ("Dana Li", "Outsider"):
            try:
                find_person(ctx, said)
            except Refusal as error:
                assert error.code == "person_unknown"
            else:
                raise AssertionError(f"{said} matched")

    card = _card(engine, sam, "set_approval_rule", {**base, "approver": "Dana"})
    assert _rows(card)[2] == ["Approver", "Dana Lee"]
    assert card["approvable"] is False
    out = door.approve(engine, card["card_id"], card["digest"], sam)
    if IS_SQLITE_RUN:  # the door refuses a second person before the card's own guard
        assert (out["kind"], out["code"]) == ("refusal", "single_person")
    else:
        assert (out["kind"], out["code"]) == ("refusal", "forbidden")
        assert "administer_users" in out["text"]
    _posted(engine, owner, card)
    assert refused("set_approval_rule", {**base, "approver": "Dana Lee"})["code"] == "rule_exists"


def test_a_rule_changed_before_approval_gives_a_fresh_card(engine):
    """Test 9: a rule set between propose and approval supersedes the card and proposes a fresh one with the group;
    the rule removed before that one is approved supersedes it again, and the fresh card carries no group."""
    people = _people(engine)
    owner, sam, lisa = people["owner"], people["Sam"], people["Lisa"]
    _supplier(engine, owner)
    bill = _bill(engine, sam, "2400.00", "rule-change")
    assert _needs(engine, bill["card_id"]) == {"amount": "2400.00"}
    _rule(engine, owner, "record_bill", "1000.00", "Lisa")
    fresh = door.approve(engine, bill["card_id"], bill["digest"],
                         door.person(engine) if IS_SQLITE_RUN else sam)  # file books: only the owner approves
    assert (fresh["kind"], fresh["replaces"]) == ("card", True)
    assert _status(engine, bill["card_id"]) == "superseded"
    assert _needs(engine, fresh["card_id"])["approvers"] == _ids(people, "Lisa", "owner")

    _posted(engine, owner, _card(engine, owner, "remove_approval_rule",
                                 {"document": "record_bill", "from_amount": "1000.00"}))
    again = door.approve(engine, fresh["card_id"], fresh["digest"],
                         door.person(engine) if IS_SQLITE_RUN else lisa)  # file books: only the owner approves
    assert (again["kind"], again["replaces"]) == ("card", True)
    assert _status(engine, fresh["card_id"]) == "superseded"
    assert _needs(engine, again["card_id"]) == {"amount": "2400.00"}
    _posted(engine, lisa, again)


def test_remove_and_list_rules(engine):
    """Test 10: the read answers the rules in order (document, from amount, approver, applies to), for one
    document when asked; a remove card takes one rule away, and the rule left for everyone stays."""
    people = _people(engine)
    owner, sam = people["owner"], people["Sam"]
    _rule(engine, owner, "record_bill", "5000.00", "Priya")
    _rule(engine, owner, "record_bill", "1000.00", "Priya", applies_to="Sam")
    _rule(engine, owner, "record_bill", "1000.00", "Lisa")
    _rule(engine, owner, "create_invoice", "400.00", "Lisa")
    read = _rules(engine, sam)
    assert [(r["document"], r["from_amount"], r["approver"], r["applies_to"]) for r in read["data"]["rules"]] == [
        ("create_invoice", "400.00", "Lisa", ""), ("record_bill", "1000.00", "Lisa", ""),
        ("record_bill", "1000.00", "Priya", "Sam"), ("record_bill", "5000.00", "Priya", "")]
    assert read["text"].startswith("4 approval rules: create_invoice from 400.00 USD: Lisa, for everyone; ")
    assert [a["value"] for a in read["amounts"]] == ["400.00", "1000.00", "1000.00", "5000.00"]
    one = _rules(engine, sam, document="create_invoice")
    assert [r["approver"] for r in one["data"]["rules"]] == ["Lisa"]

    missing = door.act(engine, "remove_approval_rule",
                       {"document": "record_bill", "from_amount": "2000.00"}, owner)
    assert missing["code"] == "no_rule"
    assert [c["label"] for c in missing["choices"]] == [
        "record_bill from 1,000.00: Lisa, for everyone", "record_bill from 1,000.00: Priya, for Sam",
        "record_bill from 5,000.00: Priya, for everyone"]
    card = _card(engine, owner, "remove_approval_rule",
                 {"document": "record_bill", "from_amount": "1000", "applies_to": "Sam"})
    assert card["title"] == "Remove an approval rule"
    assert _rows(card) == [["Document", "record_bill"], ["From", "1,000.00 USD"],
                                         ["Approver", "Priya"], ["Applies to", "Sam"],
                                         ["Holds for", "supplier bills, also from drafts and the move-in"]]
    done = _posted(engine, owner, card)
    assert done["text"] == "Removed the approval rule: record_bill from 1,000.00 USD: Priya, for Sam."
    left = _rules(engine, sam, document="record_bill")
    assert [(r["from_amount"], r["approver"], r["applies_to"]) for r in left["data"]["rules"]] == [
        ("1000.00", "Lisa", ""), ("5000.00", "Priya", "")]


@pytest.mark.postgres_only("roles and grants")
def test_reading_with_the_app_off_and_a_backup_round_trip(engine, tmp_path, pg_new):  # noqa: F811
    """Test 11: with the app off, a bill over a band reads as today and the rule cards refuse as tools of an app
    that is off (the door offers to switch it on, as for any app that is off); switched on again, the band holds.
    A backup round trip with one rule reads it back."""
    people = _people(engine)
    owner, sam = people["owner"], people["Sam"]
    _supplier(engine, owner)
    _rule(engine, owner, "record_bill", "1000.00", "Lisa")
    with engine.begin() as conn:
        disable_plugin(conn, "approvals")
    off = _bill(engine, sam, "2400.00", "app-off")
    assert _needs(engine, off["card_id"]) == {"amount": "2400.00"}
    assert off["approvable"] is True
    _posted(engine, sam, off)
    for action, fields in (("set_approval_rule", {"document": "record_bill", "from_amount": "5000.00",
                                                  "approver": "Priya"}),
                           ("remove_approval_rule", {"document": "record_bill", "from_amount": "1000.00"}),
                           ("list_approval_rules", {})):
        out = door.act(engine, action, fields, owner)
        assert (out["kind"], out["plugin"]) == ("switch_on", "approvals"), (action, out)
    assert _status(engine, off["card_id"]) == "consumed"
    with engine.connect() as conn:
        assert conn.execute(select(metadata.tables["approval_rule"].c.from_amount)).scalars().all() == ["1000.00"]
    with engine.begin() as conn:
        enable_plugin(conn, "approvals")
    on = _bill(engine, sam, "2400.00", "app-on")
    assert _needs(engine, on["card_id"])["waits_for"] == "Lisa (bills from 1,000.00)"

    bk.backup(engine, tmp_path / "b")
    target = pg_new()
    bk.restore(tmp_path / "b", target)
    restored = open_target(target)
    try:
        with restored.connect() as conn:
            back = [dict(r) for r in conn.execute(select(metadata.tables["approval_rule"])).mappings()]
    finally:
        restored.dispose()
    assert [(r["document"], r["from_amount"], r["approver_id"], r["applies_to_id"]) for r in back] == [
        ("record_bill", "1000.00", people["Lisa"]["id"], "")]
