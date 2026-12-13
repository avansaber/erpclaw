"""change_account renames, renumbers, moves and archives an account through a card; each refusal names its reason."""
from __future__ import annotations

from datetime import date

from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx

DAY = "2026-10-20"


def _done(engine, action, fields) -> dict:
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def _card(engine, action, fields) -> dict:
    card = door.act(engine, action, fields, door.person(engine))
    assert card["kind"] == "card", card
    return card


def _refused(engine, action, fields) -> dict:
    out = door.act(engine, action, fields, door.person(engine))
    assert out["kind"] == "refusal", out
    return out


def _journal(engine, account, amount):
    return _done(engine, "record_journal", {"date": DAY, "lines": [{"account": account, "debit": amount},
                                                                    {"account": "1100", "credit": amount}]})


def _seed(engine):
    for number, name in (("6010", "Fuel"), ("6020", "Travel"), ("6030", "Supplies")):
        _done(engine, "add_account", {"name": name, "parent": "6000", "number": number})
    _journal(engine, "6010", "30.00")
    _journal(engine, "6020", "450.00")
    _journal(engine, "6030", "120.00")


def _row(engine, number) -> dict:
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return dict(conn.execute(select(m.account).where(m.account.c.company_id == ctx.company_id,
                                                         m.account.c.number == number)).mappings().one())


def _balance(engine, account_id):
    with engine.connect() as conn:
        return ledger.balance(company_ctx(conn), account_id, date.max)


def _lines(engine, account_id) -> int:
    with engine.connect() as conn:
        return len(conn.execute(select(m.ledger_entry.c.id).where(
            m.ledger_entry.c.account_id == account_id)).all())


def _rows(card) -> list[tuple[str, str]]:
    return [(row["label"], row["value"]) for row in card["rows"][1:]]


def test_rename_renumber_move_and_archive(engine):
    _seed(engine)
    fuel = _row(engine, "6010")
    card = _card(engine, "change_account", {"account": "6010", "name": "Vehicle fuel"})
    assert card["title"] == "Change account"
    assert _rows(card) == [("Account", "6010 Fuel"), ("Name", "Fuel to Vehicle fuel")]
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    done = _done(engine, "change_account", {"account": "6010", "name": "Vehicle fuel"})
    assert done["text"] == "Changed 6010 Vehicle fuel."
    assert done["data"] == {"number": "6010", "name": "Vehicle fuel", "parent": "6000", "archived": False,
                            "role": None}
    assert done["ledger"] == []
    listed = door.act(engine, "list_accounts", {"group": "6000"}, door.person(engine))
    assert "6010 Vehicle fuel" in listed["text"]
    assert (_balance(engine, fuel["id"]), _lines(engine, fuel["id"])) == (30, 1)

    done = _done(engine, "change_account", {"account": "6010", "number": "6015"})
    assert done["text"] == "Changed 6015 Vehicle fuel."
    assert _refused(engine, "list_transactions", {"account": "6010"})["code"] == "account_unknown"
    assert _row(engine, "6015")["id"] == fuel["id"]
    assert _balance(engine, fuel["id"]) == 30

    _done(engine, "add_account", {"name": "Vehicle costs", "parent": "6000", "number": "6500", "is_group": True})
    card = _card(engine, "change_account", {"account": "6015", "parent": "6500"})
    assert _rows(card) == [("Account", "6015 Vehicle fuel"), ("Parent", "6000 Expenses to 6500 Vehicle costs")]
    done = _done(engine, "change_account", {"account": "6015", "parent": "6500"})
    assert done["data"]["parent"] == "6500"
    assert _row(engine, "6015")["parent_id"] == _row(engine, "6500")["id"]
    assert _balance(engine, fuel["id"]) == 30
    with engine.connect() as conn:
        assert ledger.trial_balance_difference(company_ctx(conn)) == 0

    travel = _row(engine, "6020")
    card = _card(engine, "change_account", {"account": "6020", "archived": True})
    assert _rows(card) == [("Account", "6020 Travel"), ("Archived", "no to yes")]
    assert card["warnings"] == ["New postings to 6020 will be refused; old entries stay."]
    done = _done(engine, "change_account", {"account": "6020", "archived": True})
    assert done["data"]["archived"] is True
    out = _refused(engine, "record_journal", {"date": DAY, "lines": [{"account": "6020", "debit": "5.00"},
                                                                     {"account": "1100", "credit": "5.00"}]})
    assert out["code"] == "frozen_account"
    assert (_balance(engine, travel["id"]), _lines(engine, travel["id"])) == (450, 1)
    assert _refused(engine, "change_account", {"account": "6020", "name": "Trips"})["code"] == "frozen_account"

    done = _done(engine, "change_account", {"account": "6020", "archived": False})
    assert done["data"]["archived"] is False
    _journal(engine, "6020", "5.00")
    assert _balance(engine, travel["id"]) == 455
    with engine.connect() as conn:
        audit = conn.execute(select(m.audit_log.c.detail).where(
            m.audit_log.c.document_id == fuel["id"], m.audit_log.c.action == "change_account")).scalars().all()
    assert len(audit) == 3


def test_fixed_last_role_group_and_root_refusals(engine):
    _seed(engine)
    out = _refused(engine, "change_account", {"account": "1200", "number": "1250"})
    assert out["code"] == "account_number_fixed"
    assert out["text"] == "1200 Accounts Receivable keeps its number: the books find it by that number."
    assert _refused(engine, "change_account", {"account": "1200", "archived": True})["code"] == "account_number_fixed"
    assert _refused(engine, "change_account", {"account": "2100", "archived": True})["code"] == "last_role_account"
    out = _refused(engine, "change_account", {"account": "5000", "archived": True})
    assert out["code"] == "group_not_empty"
    assert out["text"] == "5000 Cost of Goods Sold still holds live accounts; archive them first."
    out = _refused(engine, "change_account", {"account": "6020", "parent": "1000"})
    assert out["code"] == "root_change_with_entries"
    assert out["text"] == "6020 Travel or its children hold postings; it stays under expense."
    _done(engine, "add_account", {"name": "Spare", "parent": "6000", "number": "6040"})
    out = _refused(engine, "change_account", {"account": "6040", "parent": "1000"})
    assert out["code"] == "root_change"
    assert out["text"] == "6040 Spare is an expense account; it stays under an expense group."
    assert _refused(engine, "change_account", {"account": "6000", "parent": "6000"})["code"] == "parent_cycle"
    assert _refused(engine, "change_account", {"account": "6020", "parent": "6030"})["code"] == "parent_not_group"
    assert _refused(engine, "change_account", {"account": "6020", "number": "6030"})["code"] == "account_number_used"
    assert _refused(engine, "change_account", {"account": "6020", "name": "supplies"})["code"] == "account_exists"
    assert _refused(engine, "change_account", {"account": "6020"})["code"] == "change_missing"
    # a fixed number keeps its number and stays live, and still takes a new name and a group of its root
    _done(engine, "change_account", {"account": "1200", "name": "Customers owe us"})
    _done(engine, "change_account", {"account": "6830", "parent": "5000"})

    _done(engine, "merge_accounts", {"source": "6020", "target": "6030"})
    out = _refused(engine, "change_account", {"account": "6020", "archived": False})
    assert out["code"] == "account_merged"
    assert out["text"] == "6020 Travel is merged into 6030 Supplies; it stays archived."
    assert _row(engine, "6020")["frozen"] is True


def test_role_only_calls_read_as_today(engine):
    owner = door.person(engine)
    card = door.act(engine, "change_account", {"account": "6100", "role": "depreciation"}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Change an account's role"
    assert _rows(card) == [("Account", "6100 Rent"), ("Role", "none → depreciation")]
    before = _row(engine, "6100")
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "6100 Rent now holds the depreciation role."
    assert posted["data"] == {"number": "6100", "name": "Rent", "role": "depreciation"}
    after = _row(engine, "6100")
    assert {k: v for k, v in after.items() if k != "account_type"} == \
        {k: v for k, v in before.items() if k != "account_type"}
    assert after["account_type"] == "depreciation"
