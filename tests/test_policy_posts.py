"""Routine entries within the owner's posting limit post with no card; every other write asks as before.

The demo books are in USD. The owner sets a limit of 500.00 by its card first. Figures are worked out by hand: an
invoice of one Motor Housing Unit at 120.00 posts 120.00 to receivables and 120.00 to sales; 400.00 EUR at 1.08 is 432.00
in the books and 500.00 EUR at 1.08 is 540.00.
"""
from __future__ import annotations

import dataclasses
import json
from decimal import Decimal

import pytest
from sqlalchemy import func, select, update

from erpclaw_core import administration, approvals, door, policy
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, new_id
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.plugins import REGISTRY, Registry

POSTED = "Posted within the owner's limit, without a card. Rechecked before saving."
MARK = "posted within the owner's limit"


def invoice(amount: str, customer: str = "Hooli", **extra) -> dict:
    """An invoice of Motor Housing Units (listed at 120.00) whose total is `amount`: one unit at `amount` up to
    120.00, else five units at a fifth of it (600.00 is 5 at 120.00, 500.00 is 5 at 100.00)."""
    quantity = 5 if Decimal(amount) > Decimal("120.00") else 1
    rate = format(Decimal(amount) / quantity, ".2f")
    return {"customer": customer, "items": [{"item": "Motor Housing Unit", "quantity": str(quantity), "rate": rate}],
            **extra}


def person(engine, name: str, rights: list[str]) -> dict:
    """A person on the demo company with these rights, as the door sees them."""
    with engine.begin() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, name, rights, [company])
    return door.person(engine, name)


def priya(engine) -> dict:
    """The bookkeeper: she may view and draft, never approve."""
    return person(engine, "Priya", ["view", "draft"])


def set_limit(engine, owner: dict, amount: str) -> dict:
    """The owner's limit card, approved by the owner."""
    card = door.act(engine, "set_policy_limit", {"amount": amount}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def card_row(engine, card_id: str) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(m.approval).where(m.approval.c.id == card_id)).mappings().one())


def latest_card(engine, contract: str) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(m.approval).where(m.approval.c.contract == contract).order_by(
            m.approval.c.created_at.desc()).limit(1)).mappings().one())


def postings(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.posting)).scalar_one()


def asks(engine, who: dict, action: str, fields: dict, conversation_id: str | None = None) -> dict:
    """The write returns a card and posts nothing."""
    before = postings(engine)
    out = door.act(engine, action, fields, who, conversation_id)
    assert out["kind"] == "card", out
    assert postings(engine) == before
    return out


def posts(engine, who: dict, action: str, fields: dict, conversation_id: str | None = None) -> dict:
    """The write posts at once, with no card left waiting."""
    out = door.act(engine, action, fields, who, conversation_id)
    assert out["kind"] == "posted", out
    assert POSTED in out["text"]
    assert card_row(engine, out["card_id"])["status"] == "consumed"
    return out


def test_a_routine_entry_within_the_limit_posts_with_no_card(engine):
    """Tests 5, 6 and 16: at a limit of 500.00, an invoice of 120.00 posts with no card through the one approval
    path (an approval row, an outcome, the ledger 120.00 a side, the audit mark, the policy words in the answer and
    the outcome, today's footer on the stored card); 600.00 asks; 500.00, equal to the limit, posts. At a limit of
    0.00 an invoice of 1.00 asks."""
    owner = door.person(engine)
    set_limit(engine, owner, "500.00")
    before = postings(engine)
    out = posts(engine, owner, "create_invoice", invoice("120.00"))
    assert (out["prepared_by"], out["approved_by"]) == ("owner", "owner")
    assert postings(engine) == before + 1
    [entry] = out["ledger"]
    sides = sorted((line["side"], line["amount"]) for line in entry["lines"])
    assert sides == [("credit", "120.00"), ("debit", "120.00")]
    row = card_row(engine, out["card_id"])
    assert row["approved_by"] == owner["id"] and row["principal_id"] == owner["id"]
    stored = json.loads(row["card_json"])
    assert stored["needs"] == {"amount": "120.00"}
    assert stored["footer"].endswith(approvals.footer_for(False))
    assert POSTED not in stored["footer"]
    with engine.connect() as conn:
        outcome = conn.execute(select(m.operation_outcome).where(
            m.operation_outcome.c.approval_id == out["card_id"])).mappings().one()
        detail = conn.execute(select(m.audit_log.c.detail).where(
            m.audit_log.c.approval_id == out["card_id"],
            m.audit_log.c.action == "commit:create_invoice")).scalar_one()
    assert outcome["status"] == "committed"
    assert json.loads(outcome["result_json"])["text"].endswith(POSTED)
    detail = json.loads(detail)
    assert detail[policy.AUDIT_FIELD] == MARK and detail["operation_key"] == row["operation_key"]

    asks(engine, owner, "create_invoice", invoice("600.00"))
    posts(engine, owner, "create_invoice", invoice("500.00"))
    set_limit(engine, owner, "0.00")
    asks(engine, owner, "create_invoice", invoice("1.00"))


def test_the_same_post_again_within_the_limit_asks_for_a_yes(engine):
    """At a limit of 500.00 an invoice of 120.00 posts with no card. The same invoice again within 30 minutes
    makes a card that carries the repeat warning and asks for a Yes: nothing more is posted until the owner
    approves it. A different invoice within the limit still posts with no card."""
    owner = door.person(engine)
    set_limit(engine, owner, "500.00")
    first = posts(engine, owner, "create_invoice", invoice("120.00"))
    before = postings(engine)
    again = asks(engine, owner, "create_invoice", invoice("120.00"))
    row = card_row(engine, again["card_id"])
    warnings = json.loads(row["card_json"]).get("warnings", [])
    assert any(w.startswith("The same ") and " was posted " in w for w in warnings), warnings
    assert row["status"] == "pending"
    assert postings(engine) == before
    posted = door.approve(engine, again["card_id"], again["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert postings(engine) == before + 1
    assert posted["card_id"] != first["card_id"]
    posts(engine, owner, "create_invoice", invoice("100.00"))


def test_a_post_within_the_limit_carries_the_warnings_of_the_card_nobody_saw(engine):
    """A rate of 40.00 for a unit listed at 120.00 puts a warning on the card. Within the limit no card is shown, so
    the answer that posted carries the warnings of the stored card, word for word."""
    owner = door.person(engine)
    set_limit(engine, owner, "500.00")
    out = posts(engine, owner, "create_invoice", {
        "customer": "Hooli", "items": [{"item": "Motor Housing Unit", "quantity": "1", "rate": "40.00"}]})
    stored = json.loads(card_row(engine, out["card_id"])["card_json"])["warnings"]
    assert "The stated rate is below 50% or above 150% of the list price." in stored, stored
    assert out["warnings"] == stored, out


@pytest.mark.postgres_only("roles and grants")
def test_a_bookkeeper_posts_within_the_limit_and_keeps_the_news(engine):
    """Tests 7 and 17: Priya, who may not approve, posts her own invoice of 120.00 within the limit, and the
    approval names her. The owner's waiting card in a conversation is set aside by a policy post there, and the
    posted answer keeps that news."""
    owner = door.person(engine)
    set_limit(engine, owner, "500.00")
    keeper = priya(engine)
    out = posts(engine, keeper, "create_invoice", invoice("120.00"))
    assert (out["prepared_by"], out["approved_by"]) == ("Priya", "Priya")
    assert card_row(engine, out["card_id"])["approved_by"] == keeper["id"]

    talk = new_id()
    waiting = asks(engine, owner, "create_invoice", invoice("600.00"), talk)
    out = posts(engine, owner, "create_invoice", invoice("120.00"), talk)
    assert out["set_aside"]["approval_id"] == waiting["card_id"]
    assert "was set aside; nothing was saved from it" in out["set_aside"]["text"]
    assert card_row(engine, waiting["card_id"])["status"] == "superseded"


def test_a_foreign_invoice_compares_its_books_total(engine):
    """Test 8: at the stored rate 1.08, 400.00 EUR is 432.00 in the books and posts; 500.00 EUR is 540.00 and asks,
    though its invoice total is at the limit. (A rate named on the entry always asks.)"""
    owner = door.person(engine)
    card = asks(engine, owner, "add_customer", {"name": "Berlin Dental"})
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = asks(engine, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.08", "date": "2026-10-01"})
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    set_limit(engine, owner, "500.00")
    out = posts(engine, owner, "create_invoice", invoice("400.00", "Berlin Dental", currency="EUR"))
    assert json.loads(card_row(engine, out["card_id"])["card_json"])["needs"] == {"amount": "432.00"}
    card = asks(engine, owner, "create_invoice", invoice("500.00", "Berlin Dental", currency="EUR"))
    assert json.loads(card_row(engine, card["card_id"])["card_json"])["needs"] == {"amount": "540.00"}


class _Gone(Input):
    note: str = ""


def _gone_preview(ctx, inp) -> Preview:
    sh = Shown(ctx.currency)
    sh.title("Remove a planted document")
    sh.line("Note", inp.note or "none")
    return Preview(sh.card(), "gone-" + (inp.note or "x"), needs=ApprovalNeeds(amount=Decimal("50.00")))


PLANTED_REMOVAL = WriteContract("remove_planted", "plantedremoval", "destructive", "Remove a planted document.",
                                _Gone, preview=_gone_preview, commit=lambda ctx, inp, key: Result("Removed."),
                                find_by_operation_key=lambda ctx, key: None, read_set=lambda ctx, inp: [],
                                moves_money=True, amounts=("total",), policy_class="deletion")


def test_writes_that_always_ask_within_the_limit(request, engine, monkeypatch):
    """Tests 9 and 10: within the limit of 500.00 each of these returns a card: add_customer and set_item_price, both
    routine but with no stated amount on their cards, pay_supplier 50.00 (money out), an invoice mail, an invoice of
    120.00 with email (its card's own class is mails) and a planted removal that states 50.00 (a deletion)."""
    from service_plugins import install
    from test_moves_money import _scenarios
    from test_plugins import plug

    assert {name: REGISTRY.contracts[name].policy_class for name in ("add_customer", "set_item_price")} == {
        "add_customer": "routine", "set_item_price": "routine"}
    price, _words = _scenarios()["set_item_price"](request, engine)
    owner = door.person(engine)
    card = asks(engine, owner, "add_supplier", {"name": "Lakeside Paper Supply"})
    door.approve(engine, card["card_id"], card["digest"], owner)
    card = asks(engine, owner, "record_bill", {"supplier": "Lakeside Paper Supply", "date": "2026-10-16",
                                              "lines": [{"account": "Electricity", "amount": "1500.00"}]})
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    set_limit(engine, owner, "500.00")

    card = asks(engine, owner, "add_customer", {"name": "Juniper Instruments"})
    assert "needs" not in json.loads(card_row(engine, card["card_id"])["card_json"])
    card = asks(engine, owner, "set_item_price", price)
    assert "needs" not in json.loads(card_row(engine, card["card_id"])["card_json"])
    card = asks(engine, owner, "pay_supplier", {"supplier": "Lakeside Paper Supply", "amount": "50.00"})
    assert json.loads(card_row(engine, card["card_id"])["card_json"])["needs"] == {"amount": "50.00"}

    card = asks(engine, owner, "create_invoice", invoice("120.00", email=True))
    stored = json.loads(card_row(engine, card["card_id"])["card_json"])
    assert (stored["needs"], stored["policy_class"]) == ({"amount": "120.00"}, "mails")
    posts(engine, owner, "create_invoice", invoice("120.00"))
    mail, _words = _scenarios()["email_invoice"](request, engine)
    asks(engine, owner, "email_invoice", mail)

    install(monkeypatch, engine, plug("plantedremoval", contracts=[PLANTED_REMOVAL],
                                      approval_amounts=["remove_planted"]))
    card = asks(engine, owner, "remove_planted", {"note": "old"})
    assert json.loads(card_row(engine, card["card_id"])["card_json"])["needs"] == {"amount": "50.00"}


@pytest.mark.parametrize("name, posted", [
    ("record_sales_return", True), ("write_off_stock", True), ("unbuild_kit", True), ("record_journal", True),
    ("return_to_supplier", False),  # it needs the right to reverse besides approve and post, so it asks
    ("create_credit_note", False),  # a credit note, also for goods a customer returns, is class ask
    ("post_line_entry", False),  # an expense line of the bank statement: its card is money going out
])
def test_returns_write_offs_unbuilds_and_bank_entries_within_the_limit(request, engine, name, posted):
    """Within the limit of 500.00, taking back delivered goods not yet invoiced (record_sales_return), a stock
    write-off, taking a kit apart and a journal entry that credits the bank (1100) each post with no card; a return to
    a supplier, a credit note of 280.00 and the entry for a bank statement line that paid an expense ask. Each starts
    from its own scenario of the demo books."""
    from test_moves_money import _money_scenarios

    owner = door.person(engine)
    args, _words = _money_scenarios()[name](request, engine)
    set_limit(engine, owner, "500.00")
    if not posted:
        card = asks(engine, owner, name, args)
        stated = json.loads(card_row(engine, card["card_id"])["card_json"])["needs"]["amount"]
        assert Decimal(stated) <= Decimal("500.00"), stated  # within the limit: it asks for its kind, not its size
        return
    out = posts(engine, owner, name, args)
    lines = [(line["account"], line["side"]) for entry in out["ledger"] for line in entry["lines"]]
    assert lines, out
    if name == "record_journal":
        assert ("1100", "credit") in lines, lines


def test_a_changed_read_set_asks_with_a_fresh_card(engine, monkeypatch):
    """Test 11: within the limit, the customer's row moves between the card and its approval inside one call; the
    approval's recheck sees it, so the answer is a fresh card, the first card ends with today's fresh-card words,
    and nothing posts."""
    owner = door.person(engine)
    set_limit(engine, owner, "500.00")
    checked = policy.within_limit

    def moved_then_checked(engine_, contract, approval_id):
        with engine_.begin() as conn:
            conn.execute(update(m.party).where(m.party.c.name == "Hooli").values(city="York"))
        return checked(engine_, contract, approval_id)

    monkeypatch.setattr(policy, "within_limit", moved_then_checked)
    before = postings(engine)
    out = door.act(engine, "create_invoice", invoice("120.00"), owner)
    assert out["kind"] == "card" and out["replaces"] is True
    assert postings(engine) == before
    first = latest_card(engine, "create_invoice")
    assert first["id"] == out["card_id"] and first["status"] == "pending"
    with engine.connect() as conn:
        ended = conn.execute(select(m.approval).where(m.approval.c.contract == "create_invoice",
                                                      m.approval.c.status == "superseded")).mappings().one()
    assert json.loads(ended["decision_json"])["text"] == approvals.FRESH
    assert json.loads(ended["decision_json"])["fresh_approval_id"] == out["card_id"]


@pytest.mark.postgres_only("roles and grants")
def test_named_approvers_ask(engine, monkeypatch):
    """Test 12: with a planted approval-rules filler that names the owner as approver for every amount, an invoice
    of 120.00 within the limit returns a card carrying the group. The approvals app fills nothing in these books,
    so the planted filler is the only one."""
    from erpclaw_core.plugins import REGISTRY, disable_plugin, enabled_plugins, install_record
    from test_plugins import plug

    owner = door.person(engine)
    set_limit(engine, owner, "500.00")
    keeper = priya(engine)

    def filler(ctx, contract_name, amount_text, currency, preparer_id):
        return ([owner["id"]], "the owner")

    with engine.begin() as conn:  # the planted filler is the slot's only one: the approvals app is off, its fill out
        disable_plugin(conn, "approvals")
    with engine.connect() as conn:
        assert "approvals" not in enabled_plugins(conn)
    planted = plug("plantedrules", slots={"approval_rules": filler})
    app = REGISTRY.plugins["approvals"]
    app = dataclasses.replace(app, slots={}, manifest=app.manifest.model_copy(update={"slots": {}}))
    Registry().fill([app if n == "approvals" else REGISTRY.plugins[n] for n in REGISTRY.order] + [planted])
    monkeypatch.setitem(REGISTRY.plugins, planted.name, planted)
    if "approval_rules" not in REGISTRY.slots:
        monkeypatch.setitem(REGISTRY.slots, "approval_rules", {})
    monkeypatch.setitem(REGISTRY.slots["approval_rules"], planted.name, filler)
    with engine.begin() as conn:
        install_record(conn, planted)
    card = asks(engine, keeper, "create_invoice", invoice("120.00"))
    assert json.loads(card_row(engine, card["card_id"])["card_json"])["needs"] == {
        "amount": "120.00", "approvers": [owner["id"]], "waits_for": "the owner"}


@pytest.mark.postgres_only("a second person: the single-person edition has one")
def test_a_limit_lowered_after_the_card_is_made_keeps_it_waiting(engine):
    """A routine card made within the limit does not post as a policy post once the limit has been
    lowered below its amount: nothing is saved and the card stays waiting."""
    owner = door.person(engine)
    set_limit(engine, owner, "500.00")
    keeper = priya(engine)
    outcome = approvals.propose(engine, REGISTRY.contracts["create_invoice"], invoice("120.00"),
                                principal=keeper)
    assert outcome.status == "card", outcome
    set_limit(engine, owner, "100.00")
    before = postings(engine)
    with pytest.raises(Refusal) as caught:
        approvals.approve(engine, outcome.approval_id, outcome.digest, principal=keeper,
                          policy_post=True)
    assert caught.value.code == "forbidden"
    assert postings(engine) == before
    assert card_row(engine, outcome.approval_id)["status"] == "pending"
