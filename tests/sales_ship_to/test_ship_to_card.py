"""The shipping address card through the door: its title, rows, books line
and result, the stored row, and the replay read from the outcome row."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY

from erpclaw_sales import tables as t
from erpclaw_sales.addresses import address_text, shipping_row
from erpclaw_sales.ship_to import SHIP_TO_CONTRACT, SetShipToAddress

from ship_books import make_order, owner, play, rows

SHIPPING = {"customer": "Hooli", "address_line1": "9 Warehouse Avenue", "city": "Shelbyville",
            "postcode": "54321", "country": "US"}


def _stored(eng, customer="Hooli"):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        party = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.name == customer,
            m.party.c.kind == "customer")).scalar_one()
        return shipping_row(ctx, party)


def test_card_title_rows_books_and_result(engine):
    who = owner(engine)
    card, posted = play(engine, who, "set_ship_to_address", SHIPPING)
    assert card["title"] == "Set the shipping address of Hooli"
    shown = rows(card)
    assert ("Customer", "Hooli") in shown
    assert ("Address", "9 Warehouse Avenue") in shown
    assert ("City", "Shelbyville") in shown
    assert ("Postcode", "54321") in shown
    assert ("Country", "US") in shown
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    assert card.get("amounts", []) == []
    assert posted["text"] == "Saved the shipping address of Hooli."
    assert posted["data"] == {"customer": "Hooli"}
    assert posted["ledger"] == []


def test_commit_stores_one_shipping_row(engine):
    play(engine, owner(engine), "set_ship_to_address", SHIPPING)
    found = _stored(engine)
    assert found is not None
    assert found["kind"] == "shipping"
    assert found["address_line1"] == "9 Warehouse Avenue"
    assert found["address_line2"] is None
    assert found["city"] == "Shelbyville"
    assert found["postcode"] == "54321"
    assert found["country"] == "US"
    assert address_text(found) == "9 Warehouse Avenue, Shelbyville, 54321, US"


def test_second_line_joins_the_address_row(engine):
    card, _ = play(engine, owner(engine), "set_ship_to_address",
                   {**SHIPPING, "address_line2": "Building 2"})
    assert ("Address", "9 Warehouse Avenue; Building 2") in rows(card)
    assert _stored(engine)["address_line2"] == "Building 2"


def _committed(eng, contract, fields):
    """One card proposed and approved through the approval service; its outcome."""
    card = approvals.propose(eng, contract, dict(fields))
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(eng, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    return out


def test_replay_read_returns_the_committed_result(engine):
    out = _committed(engine, SHIP_TO_CONTRACT, SHIPPING)
    billing = _committed(engine, REGISTRY.contracts["set_billing_address"],
                         {**SHIPPING, "address_line1": "1 Market Street"})
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        again = SHIP_TO_CONTRACT.find_by_operation_key(ctx, out.operation_key)
        assert again is not None
        assert again.text == "Saved the shipping address of Hooli."
        assert again.data == {"customer": "Hooli"}
        assert SHIP_TO_CONTRACT.find_by_operation_key(ctx, billing.operation_key) is None
        assert SHIP_TO_CONTRACT.find_by_operation_key(ctx, "0" * 32) is None


def test_read_set_names_company_party_and_stored_row(engine):
    inp = SetShipToAddress(customer="Hooli", address_line1="9 Warehouse Avenue", city="Shelbyville",
                           postcode="54321", country="US")
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        party = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.name == "Hooli")).scalar_one()
        assert SHIP_TO_CONTRACT.read_set(ctx, inp) == [("company", ctx.company_id), ("party", party)]
    play(engine, owner(engine), "set_ship_to_address", SHIPPING)
    with engine.connect() as conn:
        after = SHIP_TO_CONTRACT.read_set(company_ctx(conn), SetShipToAddress(
            customer="Hooli", address_line1="9 Warehouse Avenue"))
    assert ("sales_customer_address", _stored(engine)["id"]) in after


def test_shipping_address_changes_no_order_that_exists(engine):
    who = owner(engine)
    number = make_order(engine, who)
    with engine.connect() as conn:
        before = dict(conn.execute(select(t.order).where(
            t.order.c.number == number)).mappings().one())
    play(engine, who, "set_ship_to_address", SHIPPING)
    with engine.connect() as conn:
        after = dict(conn.execute(select(t.order).where(
            t.order.c.number == number)).mappings().one())
    assert after == before
