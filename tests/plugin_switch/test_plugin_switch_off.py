"""The switch_off_plugin card: refusals, the open-work count, and approval switches the plugin off."""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import approvals, db, door, models as m, setup
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_core.masters import create_party
from erpclaw_core.plugins import REGISTRY, disable_plugin


def _new_books():
    """Books set up by the owner's card: the default plugins on, every other one off."""
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    card = approvals.propose(eng, REGISTRY.contracts["set_up_company"],
                             {"name": "Stark Manufacturing", "currency": "USD",
                              "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC"})
    assert card.status == "card", (card.status, card.text)
    assert approvals.approve(eng, card.approval_id, card.digest).status == "committed"
    return eng


@pytest.fixture
def books():
    eng = _new_books()
    try:
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _status(eng, name: str) -> str:
    with eng.connect() as conn:
        return conn.execute(select(m.plugin_install.c.status).where(m.plugin_install.c.name == name)).scalar_one()


def _approve(eng, owner, action: str, fields: dict) -> dict:
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _tool_names(eng, owner) -> set[str]:
    return {t["function"]["name"] for t in door.tools(eng, owner)}


def _draft(eng, number: str, total: str, posting_date: date) -> None:
    """A draft sales invoice row: nothing posted."""
    from erpclaw_sales.tables import invoice

    with eng.begin() as conn:
        ctx = company_ctx(conn)
        customer = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer")).scalar_one_or_none()
        if customer is None:
            customer = create_party(ctx, "customer", "Draft Customer")
        conn.execute(invoice.insert().values(
            id=new_id(), company_id=ctx.company_id, number=number, customer_id=customer,
            posting_date=posting_date, due_date=posting_date, currency="USD",
            total=Decimal(total), outstanding=Decimal("0.00"), rate=None,
            functional_currency=ctx.currency, functional_total=Decimal(total),
            functional_outstanding=Decimal("0.00"), status="draft", created_at=now()))


def test_switch_off_unused_plugin_then_on(books):
    owner = door.person(books)
    _approve(books, owner, "switch_on_plugin", {"plugin": "manufacturing"})
    assert "complete_manufacturing" in _tool_names(books, owner) or any(
        REGISTRY.contract_plugin.get(n) == "manufacturing" for n in _tool_names(books, owner))
    posted = _approve(books, owner, "switch_off_plugin", {"plugin": "manufacturing"})
    assert posted["text"] == "The Manufacturing app is off.", posted
    assert posted["data"] == {"plugin": "manufacturing", "status": "off"}, posted
    assert _status(books, "manufacturing") == "disabled"
    listed = door.act(books, "list_plugins", {}, owner)
    assert {"name": "manufacturing", "status": "off"}.items() <= next(
        r for r in listed["data"]["rows"] if r["name"] == "manufacturing").items()
    assert not any(REGISTRY.contract_plugin.get(n) == "manufacturing" for n in _tool_names(books, owner))
    assert "switch_off_plugin" in _tool_names(books, owner)
    posted = _approve(books, owner, "switch_on_plugin", {"plugin": "manufacturing"})
    assert posted["text"] == "The Manufacturing app is on.", posted
    assert _status(books, "manufacturing") == "installed"


def test_switch_off_refuses_while_postings(books):
    owner = door.person(books)
    _approve(books, owner, "add_customer", {"name": "Acme Retail"})
    _approve(books, owner, "add_item", {"name": "Widget", "price": "40.00", "unit": "each", "kind": "service"})
    card = door.act(books, "create_invoice", {
        "customer": "Acme Retail", "items": [{"item": "Widget", "quantity": "1", "rate": "40.00"}]}, owner)
    assert card["kind"] == "card", card
    created = door.approve(books, card["card_id"], card["digest"], owner)
    assert created["kind"] == "posted", created
    with books.connect() as conn:
        assert conn.execute(select(m.posting.c.id).where(m.posting.c.voucher_type == "sales_invoice")).first()
    refused = door.act(books, "switch_off_plugin", {"plugin": "sales"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "plugin_has_postings", refused
    assert _status(books, "sales") == "installed"


def test_switch_off_refuses_while_dependents(books):
    owner = door.person(books)
    refused = door.act(books, "switch_off_plugin", {"plugin": "sales_quotes"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "plugin_has_dependents", refused
    assert refused["text"] == ("Sales quotes cannot be switched off while Sales, Sales documents need it; "
                               "switch those off first."), refused
    assert _status(books, "sales_quotes") == "installed"


def test_switch_off_refusals_name_their_codes(books):
    owner = door.person(books)
    assert door.act(books, "switch_off_plugin", {"plugin": "core"}, owner)["code"] == "plugin_is_core"
    assert door.act(books, "switch_off_plugin", {"plugin": "exchange_rates"}, owner)["code"] == "plugin_already_off"
    assert door.act(books, "switch_off_plugin", {"plugin": "nothing_here"}, owner)["code"] == "plugin_unknown"


def test_switch_off_counts_open_work(books):
    owner = door.person(books)
    with books.begin() as conn:  # each needs sales and none has postings in these books
        for name in ("sales_documents", "payments", "warehouse"):
            if _recorded_on(conn, name):
                disable_plugin(conn, name)
    _draft(books, "INV-2026-0001", "400.00", date(2026, 3, 1))
    _draft(books, "INV-2026-0002", "150.00", date(2026, 4, 1))
    card = door.act(books, "switch_off_plugin", {"plugin": "sales"}, owner)
    assert card["kind"] == "card", card
    shown = json.dumps(card)
    assert "2 draft invoices" in shown, shown
    assert "submit_invoice" in shown and "cancel_invoice" in shown, shown
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "The Sales app is off."
    assert _status(books, "sales") == "disabled"


def _recorded_on(conn, name: str) -> bool:
    return conn.execute(select(m.plugin_install.c.status).where(
        m.plugin_install.c.name == name)).scalar_one_or_none() == "installed"
