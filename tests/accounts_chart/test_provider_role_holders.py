"""Payment providers: each clearing account may hold the clearing role; fees stay with one account."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_chart.chart import MULTI_ACCOUNT_ROLES
from erpclaw_core import door
from erpclaw_core import models as m


def _role(engine, number) -> str | None:
    with engine.connect() as conn:
        return conn.execute(select(m.account.c.account_type).where(
            m.account.c.number == number)).scalar_one()


def _approved(engine, owner, contract, fields) -> dict:
    card = door.act(engine, contract, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def test_a_second_provider_clearing_account_is_accepted(engine):
    owner = door.person(engine)
    _approved(engine, owner, "add_account", {"name": "Stripe Clearing", "parent": "1000", "number": "1195"})
    _approved(engine, owner, "add_account", {"name": "PayPal Clearing", "parent": "1000", "number": "1196"})
    first = _approved(engine, owner, "change_account", {"account": "1195", "role": "provider_clearing"})
    assert first["text"] == "1195 Stripe Clearing now holds the provider_clearing role."
    second = _approved(engine, owner, "change_account", {"account": "PayPal Clearing", "role": "provider_clearing"})
    assert second["text"] == "1196 PayPal Clearing now holds the provider_clearing role."
    assert second["data"] == {"number": "1196", "name": "PayPal Clearing", "role": "provider_clearing"}
    assert (_role(engine, "1195"), _role(engine, "1196")) == ("provider_clearing", "provider_clearing")


def test_a_second_provider_fees_account_is_refused(engine):
    owner = door.person(engine)
    _approved(engine, owner, "add_account", {"name": "Stripe Fees", "parent": "6000", "number": "6410"})
    _approved(engine, owner, "add_account", {"name": "PayPal Fees", "parent": "6000", "number": "6420"})
    _approved(engine, owner, "change_account", {"account": "6410", "role": "provider_fees"})
    out = door.act(engine, "change_account", {"account": "6420", "role": "provider_fees"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "several_provider_fees_accounts"
    assert out["text"] == ("6410 Stripe Fees already holds the provider_fees role, "
                           "and only one account may hold it.")
    assert (_role(engine, "6410"), _role(engine, "6420")) == ("provider_fees", None)


def test_roles_found_by_their_one_holder_stay_single():
    """The control and system roles that code finds by role alone keep one holder each."""
    one_holder = {"receivable", "payable", "retained_earnings", "opening_balance", "rounding",
                  "provider_fees", "provider_chargebacks", "stock_adjustment", "stock_write_off",
                  "stock_received_not_billed", "cost_of_goods_sold", "sales_returns",
                  "exchange_gain_loss_realised", "exchange_gain_loss_unrealised",
                  "opening_clearing", "suspense", "purchase_price_variance", "standard_cost_variance"}
    assert one_holder <= set(m.ACCOUNT_TYPES)
    assert not one_holder & MULTI_ACCOUNT_ROLES
    assert "provider_clearing" in MULTI_ACCOUNT_ROLES
