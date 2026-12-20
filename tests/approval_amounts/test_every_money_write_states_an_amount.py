"""Every write that moves money states its approval amount in the books currency on its card, so no money card
escapes the approval rules. A write that stores a money figure but posts nothing sits on the named exception list
below, with its reason, and states no amount. Figures are in the books currency (USD), worked out by hand."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.contracts import moves_money
from erpclaw_core.plugins import REGISTRY
from test_moves_money import _money_scenarios, _scenarios, approve_leaves_money  # tests/ is on the path

# The writes that state no approval amount, each with its one reason. A card with no amount is never banded by an
# amount rule, so only a write that posts nothing to the books belongs here.
NO_APPROVAL_AMOUNT = {
    "add_item": "It stores the item's selling price and posts nothing.",
    "import_movein_items": "It stores each moved-in item's selling price and posts nothing.",
    "set_item_price": "It stores a price list rate and posts nothing.",
    "plan_stock_count": "It stores each plan line's expected value and posts nothing.",
    "create_recurring_invoice": "It stores a schedule's rates and posts nothing; each run states its own total.",
    "change_recurring_invoice": "It changes a schedule's rates and posts nothing; each run states its own total.",
    "send_due_reminders": "It sends reminders of what customers owe and posts nothing.",
    "send_payment_reminder": "It sends one reminder of what a customer owes and posts nothing.",
    "create_estimate": "It stores an estimate and posts nothing; its conversion states the invoice total.",
    "change_estimate": "It changes an estimate and posts nothing; its conversion states the invoice total.",
}
# the three writes the exception test plays to the end
POSTS_NOTHING = ("import_movein_items", "set_item_price", "plan_stock_count")
COVERED = sorted({n for n, c in REGISTRY.contracts.items() if c.effect != "read" and moves_money(c)}
                 | (set(NO_APPROVAL_AMOUNT) - set(POSTS_NOTHING)))


def _listed(name: str) -> bool:
    plugin = REGISTRY.plugins[REGISTRY.contract_plugin[name]]
    return name in (plugin.manifest.approval_amounts or [])


def _stored_needs(engine, card_id: str) -> dict | None:
    with engine.connect() as conn:
        raw = conn.execute(select(m.approval.c.card_json).where(m.approval.c.id == card_id)).scalar_one()
    return json.loads(raw).get("needs")


def _ledger_lines(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.ledger_entry)).scalar_one()


def _card(engine, owner, action: str, fields: dict) -> tuple[dict, dict | None]:
    """A card drafted through the door, with the `needs` the books keep for it."""
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    return card, _stored_needs(engine, card["card_id"])


def _posted(engine, owner, card: dict) -> dict:
    out = door.approve(engine, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", out
    return out


def _amount(needs: dict | None) -> str | None:
    return (needs or {}).get("amount")


@pytest.mark.parametrize("name", COVERED)
def test_no_money_write_is_silent(request, engine, name):
    """Test 1, the guard: every write that moves money is listed in its manifest's approval_amounts, or sits on the
    named exception list with one reason; no write is both. Its card, drafted from its own scenario, then shows the
    propose check holds: a listed write states an amount, an excepted one states none."""
    contract = REGISTRY.contracts[name]
    assert contract.effect in ("write", "destructive"), f"{name} on the exception list is not a write"
    excepted = name in NO_APPROVAL_AMOUNT
    if moves_money(contract):
        assert _listed(name) or excepted, f"{name} moves money and states no approval amount"
    assert not (_listed(name) and excepted), f"{name} is both listed and on the exception list"
    if excepted:
        reason = NO_APPROVAL_AMOUNT[name]
        assert reason.strip() and reason.endswith(".") and reason.count(". ") == 0, f"{name} needs one reason"
    scenario = _money_scenarios().get(name) or _scenarios()[name]
    args, words = scenario(request, engine)
    card = approvals.propose(engine, contract, args, owner_words=words or None)
    assert card.status == "card", (card.status, card.text)
    stated = _amount(card.card.get("needs"))
    if excepted:
        assert stated is None, f"{name} is on the exception list and states {stated}"
    else:
        assert stated is not None, f"{name} is listed and states no amount"


def test_a_bill_states_its_total(engine):
    """Test 2: a 2,400.00 bill states 2400.00, and a draft of the same bill states the total it would post. The draft
    then submits, and its cancellation states the same total."""
    owner = door.person(engine)
    _posted(engine, owner, _card(engine, owner, "add_supplier", {"name": "Lakeside Paper Supply"})[0])
    bill = {"supplier": "Lakeside Paper Supply", "date": "2026-10-16",
            "lines": [{"account": "Electricity", "amount": "2400.00"}]}
    card, needs = _card(engine, owner, "record_bill", bill)
    assert _amount(needs) == "2400.00"
    _posted(engine, owner, card)
    draft, needs = _card(engine, owner, "record_bill", {**bill, "reference": "draft", "submit": False})
    assert _amount(needs) == "2400.00"
    number = _posted(engine, owner, draft)["data"]["number"]
    card, needs = _card(engine, owner, "submit_bill", {"bill": number})
    assert _amount(needs) == "2400.00"
    _posted(engine, owner, card)
    card, needs = _card(engine, owner, "cancel_bill", {"bill": number})
    assert _amount(needs) == "2400.00"


def test_a_foreign_invoice_states_its_books_total(engine):
    """Tests 3 and 4 (its foreign payment): USD books, an invoice of 400.00 EUR at 1.09 states the books total
    436.00, never 400.00. Its payment of 400.00 EUR at 1.10 states its books value 440.00, and so does the
    reversal of that payment."""
    owner = door.person(engine)
    _posted(engine, owner, _card(engine, owner, "add_customer", {"name": "Berlin Dental"})[0])
    card, needs = _card(engine, owner, "create_invoice", {
        "customer": "Berlin Dental", "currency": "EUR", "rate": "1.09",
        "items": [{"item": "Copper Wire", "quantity": "1", "rate": "400.00"}]})
    assert _amount(needs) == "436.00"
    number = _posted(engine, owner, card)["data"]["number"]
    card, needs = _card(engine, owner, "record_payment",
                        {"invoice": number, "amount": "400.00", "currency": "EUR", "rate": "1.10"})
    assert _amount(needs) == "440.00"
    payment = _posted(engine, owner, card)["data"]["number"]
    card, needs = _card(engine, owner, "reverse_payment", {"payment": payment})
    assert _amount(needs) == "440.00"


def test_a_payment_states_its_books_value(engine):
    """Test 4: paying a supplier 1,000.00 states 1000.00, and reversing that payment states the 1,000.00 it
    reopens."""
    owner = door.person(engine)
    _posted(engine, owner, _card(engine, owner, "add_supplier", {"name": "Lakeside Paper Supply"})[0])
    _posted(engine, owner, _card(engine, owner, "record_bill", {
        "supplier": "Lakeside Paper Supply", "date": "2026-10-16",
        "lines": [{"account": "Electricity", "amount": "1500.00"}]})[0])
    card, needs = _card(engine, owner, "pay_supplier", {"supplier": "Lakeside Paper Supply", "amount": "1000.00"})
    assert _amount(needs) == "1000.00"
    payment = _posted(engine, owner, card)["data"]["number"]
    card, needs = _card(engine, owner, "reverse_supplier_payment", {"payment": payment})
    assert _amount(needs) == "1000.00"


@pytest.mark.parametrize("name", POSTS_NOTHING)
def test_the_three_exception_writes_post_nothing_and_state_nothing(request, engine, name):
    """Test 5: each of the three sits on the named exception list with its reason, is absent from its manifest's
    approval_amounts, states no amount on its card, and posts nothing when approved."""
    assert NO_APPROVAL_AMOUNT[name]
    assert not _listed(name)
    args, words = _scenarios()[name](request, engine)
    ledger = _ledger_lines(engine)
    approve_leaves_money(engine, REGISTRY.contracts[name], args, words)
    assert _ledger_lines(engine) == ledger
    with engine.connect() as conn:
        raw = conn.execute(select(m.approval.c.card_json).where(m.approval.c.contract == name)
                           .order_by(m.approval.c.created_at.desc()).limit(1)).scalar_one()
    assert "needs" not in json.loads(raw)


def test_a_count_with_a_gain_states_its_value(engine):
    """Test 6: 10 Widget on hand at 12.00, counted 12: the gain of 2 at 12.00 states 24.00. Counted 12 again, the
    count matches the books and is refused count_matches before any card."""
    from erpclaw_core.common import company_ctx
    from erpclaw_stock import service as stock

    owner = door.person(engine)
    _posted(engine, owner, _card(engine, owner, "add_item", {"name": "Widget", "price": "20.00"})[0])
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Store", default=True)
        item = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id, m.item.c.name == "Widget")).scalar_one()
        stock.make_stock_item(ctx, item, "moving_average")
    card, needs = _card(engine, owner, "record_opening_stock", {
        "lines": [{"item": "Widget", "warehouse": "Main Store", "quantity": "10", "rate": "12.00"}]})
    assert _amount(needs) == "120.00"
    _posted(engine, owner, card)
    card, needs = _card(engine, owner, "record_stock_count", {"lines": [{"item": "Widget", "counted": "12"}]})
    assert _amount(needs) == "24.00"
    _posted(engine, owner, card)
    refused = door.act(engine, "record_stock_count", {"lines": [{"item": "Widget", "counted": "12"}]}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "count_matches")
