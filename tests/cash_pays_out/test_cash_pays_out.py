"""A live cash leaf of these books pays money out where the account resolver offers it: a delivery paid now, a
supplier payment and the opening position each take it and post to it. A group, a frozen account, another
company's account and an account of another type stay refused, each with the code that path gave it before (a
frozen leaf on the opening position: the code a frozen bank account gets there). The payout account of online
payments still takes a bank account only."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

import services_caller as caller
from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, new_id
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company
from move_in_support import hold_csv
from conftest import IS_SQLITE_RUN
from service_plugins import install

CASH, FROZEN, ELSEWHERE = "Petty Cash", "Old Till", "Harbor Float"
SUPPLIER = "Harbor Paper Supply"
#: what each path's resolver says to a group, an income account and a frozen leaf of these books
DOOR_REFUSALS = [("Assets", "account_unknown"), ("Sales", "account_unknown"), (FROZEN, "account_frozen")]


def _approve(eng, owner, card):
    assert card["kind"] == "card", card
    done = door.approve(eng, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def _refused(out):
    assert out["kind"] == "refusal", out
    return out["code"]


@pytest.fixture
def books(engine):
    """The demo books with a live cash leaf (Petty Cash, 1010) and an archived one (Old Till, 1020), both added
    and given the cash role through the door."""
    owner = door.person(engine)
    for name in (CASH, FROZEN):
        _approve(engine, owner, door.act(engine, "add_account", {"name": name, "parent": "Assets"}, owner))
        _approve(engine, owner, door.act(engine, "change_account", {"account": name, "role": "cash"}, owner))
    _approve(engine, owner, door.act(engine, "change_account", {"account": FROZEN, "archived": True}, owner))
    with engine.connect() as conn:
        rows = conn.execute(select(m.account.c.name, m.account.c.number, m.account.c.account_type)).all()
    assert {(name, number, kind) for name, number, kind in rows if name in (CASH, FROZEN)} == {
        (CASH, "1010", "cash"), (FROZEN, "1020", "cash")}
    return engine, owner


def _accounts(eng) -> dict[str, str]:
    with eng.connect() as conn:
        return {name: aid for name, aid in conn.execute(select(m.account.c.name, m.account.c.id))}


def _elsewhere(eng) -> str:
    """A second company in the same database with its own live cash leaf, Harbor Float. Returns the first
    company's id: from here on each card names its company."""
    other = create_company(eng, "Harbor Co")
    with eng.begin() as conn:
        group = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == other, m.account.c.number == "1000")).scalar_one()
        conn.execute(m.account.insert().values(
            id=new_id(), company_id=other, number="1150", name=ELSEWHERE, root_type="asset", account_type="cash",
            parent_id=group, normal_side="debit", is_group=False, frozen=False))
        return conn.execute(select(m.company.c.id).where(m.company.c.id != other)).scalar_one()


def _propose_refused(eng, owner, action, fields, company) -> str:
    with pytest.raises(Refusal) as caught:
        approvals.propose(eng, REGISTRY.contracts[action], fields, principal=owner, company_id=company)
    return caught.value.code


def _lines(done):
    return [(line["account"], line["side"], line["amount"]) for line in done["ledger"][0]["lines"]]


def test_a_delivery_paid_now_from_cash(books):
    """A delivery paid now from the cash leaf posts the stock against it; the other accounts are refused."""
    eng, owner = books
    _approve(eng, owner, door.act(eng, "add_supplier", {"name": SUPPLIER}, owner))
    _approve(eng, owner, door.act(eng, "add_item", {"name": "Bench Vise", "price": "45.00", "unit": "each",
                                                    "kind": "stock", "valuation_method": "fifo"}, owner))

    def delivery(paid_from):
        return {"supplier": SUPPLIER, "lines": [{"item": "Bench Vise", "quantity": "2", "rate": "30.00"}],
                "settlement": "paid_now", "paid_from": paid_from}

    for said, code in DOOR_REFUSALS:
        assert _refused(door.act(eng, "record_goods_received", delivery(said), owner)) == code, said
    card = door.act(eng, "record_goods_received", delivery(CASH), owner)
    assert card["kind"] == "card", card
    assert {row["label"]: row["value"] for row in card["rows"]}["Settlement"] == "Paid from Petty Cash (1010)"
    done = _approve(eng, owner, card)
    assert _lines(done) == [("1300", "debit", "60.00"), ("1010", "credit", "60.00")]
    if not IS_SQLITE_RUN:  # file books hold no second company's cash leaf
        ours = _elsewhere(eng)
        assert _propose_refused(eng, owner, "record_goods_received", delivery(ELSEWHERE), ours) == "account_unknown"


def test_a_supplier_payment_from_cash(books, monkeypatch):
    """The owner's payment and another plugin's payment through the core service both pay from the cash leaf;
    by name the resolver refuses the rest, and by id the payment refuses a group, an income account and another
    company's cash leaf with payment_account."""
    eng, owner = books
    install(monkeypatch, eng, caller.plugin())
    _approve(eng, owner, door.act(eng, "add_supplier", {"name": SUPPLIER}, owner))
    _approve(eng, owner, door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "date": "2026-10-20", "lines": [{"account": "6300", "amount": "300.00"}]}, owner))

    def pay(pay_from, amount="120.00"):
        return {"supplier": SUPPLIER, "amount": amount, "date": "2026-10-26", "pay_from": pay_from}

    for said, code in DOOR_REFUSALS:
        assert _refused(door.act(eng, "pay_supplier", pay(said), owner)) == code, said
    done = _approve(eng, owner, door.act(eng, "pay_supplier", pay(CASH), owner))
    assert _lines(done) == [("2100", "debit", "120.00"), ("1010", "credit", "120.00")]

    ids = _accounts(eng)
    with eng.connect() as conn:
        supplier_id = conn.execute(select(m.party.c.id).where(m.party.c.name == SUPPLIER)).scalar_one()

    def by_id(account_id, amount="80.00"):
        return {"supplier_id": supplier_id, "account_id": account_id, "amount": amount, "currency": "USD",
                "date": "2026-10-26", "reference": None}

    card = approvals.propose(eng, REGISTRY.contracts["caller_pay_supplier"], by_id(ids[CASH]))
    out = approvals.approve(eng, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    with eng.connect() as conn:
        credits = conn.execute(select(m.ledger_entry.c.credit).where(
            m.ledger_entry.c.account_id == ids[CASH])).scalars().all()
    assert sorted(credits) == [Decimal("80.00"), Decimal("120.00")]
    if IS_SQLITE_RUN:
        with eng.connect() as conn:
            ours = conn.execute(select(m.company.c.id)).scalar_one()
        harbor = None
    else:
        ours = _elsewhere(eng)
        harbor = next(aid for name, aid in _accounts(eng).items() if name == ELSEWHERE)
    for account_id in (ids["Assets"], ids["Sales"], harbor):
        if account_id is None:
            continue
        assert _propose_refused(eng, owner, "caller_pay_supplier", by_id(account_id, "10.00"), ours) == \
            "payment_account"
    if not IS_SQLITE_RUN:
        assert _propose_refused(eng, owner, "pay_supplier", pay(ELSEWHERE, "10.00"), ours) == "account_unknown"


def test_the_opening_position_holds_cash(books):
    """The opening position takes a starting figure on the cash leaf and posts it against equity; that figure is
    the hand side of the opening balances, so a balances file is refused after it."""
    eng, owner = books

    def opening(account):
        return {"bank_lines": [{"account": account, "amount": "250.00"}]}

    card = door.act(eng, "record_opening_position", opening(CASH), owner)
    assert card["kind"] == "card", card
    for said, code in [("Assets", "account_not_bank"), ("Sales", "account_not_bank"), (FROZEN, "frozen_account")]:
        assert _refused(door.act(eng, "record_opening_position", opening(said), owner)) == code, said
    assert _refused(door.act(eng, "set_up_payments", {"payout_account": CASH}, owner)) == "account_not_bank"
    done = _approve(eng, owner, card)
    assert _lines(done) == [("1010", "debit", "250.00"), ("3900", "credit", "250.00")]
    hold_csv(eng, "owner", "trial-balance.csv", b"Account,Debit,Credit\n1100,100.00,\n3900,,100.00\n")
    assert _refused(door.act(eng, "import_movein_balances", {
        "file": "trial-balance.csv", "source": "spreadsheet",
        "column_map": {"Account": "account", "Debit": "debit", "Credit": "credit"}}, owner)) == \
        "open_items_by_opening"


@pytest.mark.postgres_only("more than one company in one books file")
def test_the_opening_position_refuses_another_companys_cash(books):
    """Another company's cash leaf is no account of these books for the opening position."""
    eng, owner = books
    ours = _elsewhere(eng)
    assert _propose_refused(eng, owner, "record_opening_position",
                            {"bank_lines": [{"account": ELSEWHERE, "amount": "250.00"}]}, ours) == "account_unknown"
