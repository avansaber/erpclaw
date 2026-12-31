"""A rule for one write holds every write that makes the same kind of document.

The demo books are in USD. The rule is "create_invoice from 1,000.00: the owner". A Widget is listed at 100.00, so
50 Widgets are 5,000.00. Max is a manager (he may approve), Ben a bookkeeper (he may not).
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from erpclaw_approvals import kinds
from erpclaw_approvals.rules import declared_documents
from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.plugins import REGISTRY, load_plugins
from conftest import IS_SQLITE_RUN
from approvals.test_rule_bands import MANAGER, _person

WIDGETS = [{"item": "Widget", "quantity": "50"}]
OWNER_WAITS = "the owner (invoices from 1,000.00)"


def _yes(engine, who: dict, card: dict) -> dict:
    out = door.approve(engine, card["card_id"], card["digest"], who)
    assert out["kind"] == "posted", out
    return out


def _do(engine, who: dict, action: str, fields: dict) -> dict:
    out = door.act(engine, action, fields, who)
    if out["kind"] == "card":
        out = _yes(engine, who, out)
    assert out["kind"] == "posted", out
    return out


def _card(engine, who: dict, action: str, fields: dict) -> dict:
    out = door.act(engine, action, fields, who)
    assert out["kind"] == "card", out
    return out


def _needs(engine, card: dict) -> dict:
    with engine.connect() as conn:
        raw = conn.execute(select(m.approval.c.card_json).where(m.approval.c.id == card["card_id"])).scalar_one()
    return json.loads(raw).get("needs") or {}


def _waits_for_owner(engine, card: dict, owner: dict) -> None:
    needs = _needs(engine, card)
    assert (needs.get("approvers"), needs.get("waits_for")) == ([owner["id"]], OWNER_WAITS), needs
    assert card["approvable"] is False


def _books(engine) -> tuple[dict, dict, dict]:
    owner = door.person(engine)
    max_ = _person(engine, "Max", MANAGER)
    ben = _person(engine, "Ben", ("view", "draft"))
    _do(engine, owner, "add_customer", {"name": "Acme"})
    _do(engine, owner, "add_item", {"name": "Widget", "price": "100.00", "kind": "service"})
    _do(engine, owner, "set_approval_rule", {"document": "create_invoice", "from_amount": "1000.00",
                                             "approver": "owner"})
    return owner, max_, ben


def _quote(engine, owner: dict) -> str:
    return _do(engine, owner, "create_estimate", {"customer": "Acme", "items": WIDGETS})["data"]["number"]


def test_an_invoice_rule_holds_an_invoice_from_a_quote_and_a_draft(engine):
    """The steps: Max's invoice of 5,000.00 waits for the owner, and so does the invoice he converts
    from a quote of 5,000.00: his own Yes is refused. With a posting limit of 10,000.00 the bookkeeper's conversion
    asks and waits for the owner, and so do a draft from a quote and its submit."""
    owner, max_, ben = _books(engine)
    _waits_for_owner(engine, _card(engine, max_, "create_invoice", {"customer": "Acme", "items": WIDGETS}), owner)

    converted = _card(engine, max_, "convert_estimate", {"estimate": _quote(engine, owner)})
    _waits_for_owner(engine, converted, owner)
    if not IS_SQLITE_RUN:  # file books: only the owner says Yes at the door
        out = door.approve(engine, converted["card_id"], converted["digest"], max_)
        assert (out["kind"], out["code"]) == ("refusal", "forbidden"), out
        assert "the owner (invoices from 1,000.00)" in out["text"]
    _yes(engine, owner, converted)

    if not IS_SQLITE_RUN:  # a posting limit lets a routine entry of another person post with no card
        _do(engine, owner, "set_policy_limit", {"amount": "10000.00"})
    _waits_for_owner(engine, _card(engine, ben, "convert_estimate", {"estimate": _quote(engine, owner)}), owner)
    draft = _card(engine, ben, "convert_estimate", {"estimate": _quote(engine, owner), "submit": False})
    _waits_for_owner(engine, draft, owner)
    number = _yes(engine, owner, draft)["data"]["number"]
    _waits_for_owner(engine, _card(engine, ben, "submit_invoice", {"invoice": number}), owner)


def test_an_invoice_rule_holds_billed_project_time_and_repeating_invoices(engine):
    """Project time billed at 500.00 an hour for 8 hours (4,000.00) and the due repeating invoice of 5,000.00 that
    the Prepare button makes both wait for the owner when Max makes them."""
    from erpclaw_books_server import due_work

    owner, max_, _ben = _books(engine)
    _do(engine, owner, "add_account", {"name": "Digging", "parent": "4000", "number": "4210"})
    _do(engine, owner, "add_project", {"name": "Shed", "customer": "Acme", "bill_rate": "500.00",
                                       "cost_rate": "20.00", "income_account": "4210"})
    _do(engine, owner, "add_task", {"project": "Shed", "name": "Dig"})
    _do(engine, owner, "record_time", {"project": "Shed", "task": "Dig", "date": "2026-10-20", "hours": "8"})
    _waits_for_owner(engine, _card(engine, max_, "bill_project_time", {"project": "Shed"}), owner)

    _do(engine, owner, "create_recurring_invoice", {"customer": "Acme", "items": WIDGETS, "unit": "month",
                                                    "start_date": "2026-10-01"})
    made = due_work.prepare(engine, max_)["make_due_invoices"]
    assert made["kind"] == "card", made
    _waits_for_owner(engine, made, owner)
    _yes(engine, owner, made)


def test_the_rule_card_names_the_kind_in_words(engine):
    """The card for a rule on create_invoice says what it holds; a rule for a kind is refused when a rule at the
    same amount for the same persons stands under another name of that kind."""
    owner = door.person(engine)
    card = _card(engine, owner, "set_approval_rule", {"document": "create_invoice", "from_amount": "1000.00",
                                                     "approver": "owner"})
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Holds for"] == ("invoices, also from quotes, sales orders, project time, service visits, repeating "
                                 "invoices, deposits, the online shop, the till, drafts and the move-in")
    _yes(engine, owner, card)
    out = door.act(engine, "set_approval_rule", {"document": "convert_estimate", "from_amount": "1000.00",
                                                 "approver": "owner"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "rule_exists"), out
    assert "named create_invoice" in out["text"]
    alone = _card(engine, owner, "set_approval_rule", {"document": "cancel_invoice", "from_amount": "1000.00",
                                                      "approver": "owner"})
    assert {row["label"]: row["value"] for row in alone["rows"]}["Holds for"] == "cancel invoices only"


def test_undo_then_the_same_conversion_waits_again(engine):
    """An invoice converted from a quote, approved by the owner, then cancelled: converting the next quote waits
    for the owner again."""
    owner, max_, _ben = _books(engine)
    converted = _card(engine, max_, "convert_estimate", {"estimate": _quote(engine, owner)})
    number = _yes(engine, owner, converted)["data"]["number"]
    _do(engine, owner, "cancel_invoice", {"invoice": number})
    _waits_for_owner(engine, _card(engine, max_, "convert_estimate", {"estimate": _quote(engine, owner)}), owner)


def test_every_write_that_states_an_amount_has_a_kind_or_stands_alone_with_its_reason():
    load_plugins()
    declared = declared_documents()
    alone = [name for names in kinds.STANDS_ALONE.values() for name in names]
    assert len(alone) == len(set(alone))
    missing = declared - set(kinds.KINDS) - set(alone)
    assert not missing, f"a write states an amount and has no kind: {sorted(missing)}"
    assert not set(kinds.KINDS) & set(alone)
    assert set(kinds.KINDS) | set(alone) <= declared, sorted((set(kinds.KINDS) | set(alone)) - declared)
    assert all(kind in kinds.WORDS for made in kinds.KINDS.values() for kind in made)
    assert all(reason for reason in kinds.STANDS_ALONE)


def test_a_write_of_an_app_from_outside_is_its_own_kind(monkeypatch):
    load_plugins()
    assert kinds.kinds_of("convert_estimate") == (kinds.INVOICES,)
    plugin = REGISTRY.contract_plugin["convert_estimate"]
    monkeypatch.setitem(REGISTRY.plugins, plugin, SimpleNamespace(manifest=SimpleNamespace(publisher="Someone else")))
    assert kinds.kinds_of("convert_estimate") == ("convert_estimate",)
    assert "convert_estimate" not in kinds.rule_documents("create_invoice")
    assert kinds.rule_documents("convert_estimate") == {"convert_estimate"}


def _max_refused(engine, card: dict, max_: dict) -> None:
    if not IS_SQLITE_RUN:  # file books: only the owner says Yes at the door
        out = door.approve(engine, card["card_id"], card["digest"], max_)
        assert (out["kind"], out["code"]) == ("refusal", "forbidden"), out


def test_a_second_rule_of_the_kind_for_everyone_never_loosens_the_first(engine):
    """Rules for everyone: invoices (create_invoice) from 1,000.00 for the owner, and convert_estimate from 2,000.00
    for Max. Ben's invoice of 5,000.00 still waits for the owner alone: Max's Yes is refused."""
    owner, max_, ben = _books(engine)
    _do(engine, owner, "set_approval_rule", {"document": "convert_estimate", "from_amount": "2000.00",
                                             "approver": "Max"})
    card = _card(engine, ben, "create_invoice", {"customer": "Acme", "items": WIDGETS})
    _waits_for_owner(engine, card, owner)
    _max_refused(engine, card, max_)


def test_a_persons_own_rule_of_the_kind_never_loosens_a_rule_for_everyone(engine):
    """A rule for everyone: create_invoice from 1,000.00 for the owner; a rule for Ben only: convert_estimate from
    100.00 for Max. Ben's invoice of 5,000.00 still waits for the owner alone: Max's Yes is refused."""
    owner, max_, ben = _books(engine)
    _do(engine, owner, "set_approval_rule", {"document": "convert_estimate", "from_amount": "100.00",
                                             "approver": "Max", "applies_to": "Ben"})
    card = _card(engine, ben, "create_invoice", {"customer": "Acme", "items": WIDGETS})
    _waits_for_owner(engine, card, owner)
    _max_refused(engine, card, max_)


def test_two_rules_with_no_approver_in_common_keep_the_rule_of_the_cards_own_write(engine):
    """Rules for everyone: invoices (create_invoice) from 1,000.00 for Max, and convert_estimate from 2,000.00 for
    Priya. The owner prepares. The owner's invoice of 5,000.00 waits for Max, as its own rule says; the owner's
    conversion of a quote of 5,000.00 waits for Priya, as its own rule says. Neither card is free of a rule, and the
    owner's own Yes is refused on both."""
    owner = door.person(engine)
    max_ = _person(engine, "Max", MANAGER)
    priya = _person(engine, "Priya", MANAGER)
    _do(engine, owner, "add_customer", {"name": "Acme"})
    _do(engine, owner, "add_item", {"name": "Widget", "price": "100.00", "kind": "service"})
    for document, amount, approver in (("create_invoice", "1000.00", "Max"), ("convert_estimate", "2000.00", "Priya")):
        _do(engine, owner, "set_approval_rule", {"document": document, "from_amount": amount, "approver": approver})
    invoice = _card(engine, owner, "create_invoice", {"customer": "Acme", "items": WIDGETS})
    converted = _card(engine, owner, "convert_estimate", {"estimate": _quote(engine, owner)})
    for card, who, words in ((invoice, max_, "Max (invoices from 1,000.00)"),
                             (converted, priya, "Priya (invoices from 2,000.00)")):
        needs = _needs(engine, card)
        assert (needs.get("approvers"), needs.get("waits_for")) == ([who["id"]], words), needs
        if not IS_SQLITE_RUN:  # file books: only the owner says Yes at the door
            out = door.approve(engine, card["card_id"], card["digest"], owner)
            assert (out["kind"], out["code"]) == ("refusal", "forbidden"), out


# Each membership that the words of a kind claim: an action, and the actions whose rules hold its cards.
CLAIMED = {
    "create_invoice": ("convert_estimate", "submit_invoice", "bill_project_time", "bill_service_visit",
                       "make_due_invoices", "request_deposit", "post_shop_orders", "record_counter_sale",
                       "import_movein_open_invoices"),
    "record_bill": ("submit_bill", "import_movein_open_bills"),
    "record_payment": ("post_line_entry", "post_provider_results", "record_counter_sale", "post_shop_orders"),
    "pay_supplier": ("post_line_entry",),
    "create_credit_note": ("return_counter_sale", "post_shop_refunds", "apply_invoice_discount", "write_off_invoice"),
    "refund_customer": ("record_hand_paid_refund", "post_provider_results", "return_counter_sale",
                        "post_shop_refunds"),
    "record_expense": ("post_line_entry",),
    "record_journal": ("post_line_entry", "clear_bank_item", "movein_sign_off"),
    "record_transfer": ("post_line_entry", "post_provider_results"),
    "create_purchase_order": ("change_purchase_order", "order_from_proposals", "import_movein_open_purchase_order"),
    "create_sales_order": ("change_sales_order", "import_movein_open_order"),
    "record_goods_received": ("receive_purchase_order",),
    "record_opening_stock": ("import_movein_stock",),
    "record_stock_count": ("record_count_sheet",),
    "record_opening_position": ("import_movein_balances",),
}


@pytest.mark.parametrize("rule_for", sorted(CLAIMED))
def test_each_claimed_way_to_make_a_kind_is_held_by_its_rule(rule_for):
    load_plugins()
    for action in CLAIMED[rule_for]:
        assert rule_for in kinds.rule_documents(action), (rule_for, action)
        assert rule_for in kinds.rule_documents(rule_for)


def test_a_bank_line_entry_is_held_by_the_rules_of_each_kind_it_can_make():
    load_plugins()
    assert {"record_expense", "record_payment", "pay_supplier", "record_transfer",
            "record_journal"} <= kinds.rule_documents("post_line_entry")


def test_a_credit_note_rule_holds_a_discount_and_a_write_off(engine):
    """A rule: credit notes from 1,000.00 wait for the owner. The owner's invoice is 6,000.00. Max's discount of
    5,000.00 on it waits for the owner, and so does his write-off of 5,000.00: his own Yes is refused."""
    owner, max_, _ = _books(engine)
    _do(engine, owner, "set_approval_rule", {"document": "create_credit_note", "from_amount": "1000.00",
                                             "approver": "owner"})
    number = _do(engine, owner, "create_invoice", {"customer": "Acme", "items": [
        {"item": "Widget", "quantity": "60"}]})["data"]["number"]
    for action in ("apply_invoice_discount", "write_off_invoice"):
        card = _card(engine, max_, action, {"invoice": number, "amount": "5000.00"})
        needs = _needs(engine, card)
        assert (needs.get("amount"), needs.get("approvers")) == ("5000.00", [owner["id"]]), (action, needs)
        assert needs.get("waits_for") == "the owner (credit notes from 1,000.00)", needs
        assert card["approvable"] is False
        _max_refused(engine, card, max_)
