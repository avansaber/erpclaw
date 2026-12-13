"""merge_accounts points one leaf at a live leaf of the same root and role; every old line stays where it is, and
every reader of one account counts the merged lines on the target."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select

from erpclaw_core import accounts, door, ledger, profit
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.periods import Period
from erpclaw_payments.poll import _Check
from erpclaw_stock import service as stock
from erpclaw_tax.report import owed_by_tax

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


def _read(engine, action, fields) -> dict:
    out = door.act(engine, action, fields, door.person(engine))
    assert out["kind"] == "read", out
    return out


def _journal(engine, account, amount, tags=None):
    line = {"account": account, "debit": amount}
    if tags:
        line["dimensions"] = tags
    return _done(engine, "record_journal", {"date": DAY, "lines": [line, {"account": "1100", "credit": amount}]})


def _seed(engine, tags=None):
    for number, name in (("6010", "Fuel"), ("6020", "Travel"), ("6030", "Supplies")):
        _done(engine, "add_account", {"name": name, "parent": "6000", "number": number})
    _journal(engine, "6020", "450.00", tags)
    _journal(engine, "6030", "120.00", tags)


def _row(engine, number) -> dict:
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return dict(conn.execute(select(m.account).where(m.account.c.company_id == ctx.company_id,
                                                         m.account.c.number == number)).mappings().one())


def _postings(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.posting)).scalar_one()


def _rows(card) -> list[tuple[str, str]]:
    return [(row["label"], row["value"]) for row in card["rows"][1:]]


def test_merge_points_and_posts_nothing(engine):
    _seed(engine)
    travel, supplies = _row(engine, "6020"), _row(engine, "6030")
    before = _postings(engine)
    card = _card(engine, "merge_accounts", {"source": "6020", "target": "6030"})
    assert card["title"] == "Merge accounts"
    assert _rows(card) == [("Source", "6020 Travel, 450.00"), ("Target", "6030 Supplies, 120.00"),
                           ("Result", "6030 Supplies will show 570.00")]
    assert card["warnings"] == ["Old entries keep the name 6020 Travel. New postings to 6020 will be refused."]
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    done = _done(engine, "merge_accounts", {"source": "6020", "target": "6030"})
    assert done["text"] == "Merged 6020 Travel into 6030 Supplies."
    assert done["data"] == {"source": "6020", "target": "6030"}
    assert done["ledger"] == []
    merged = _row(engine, "6020")
    assert (merged["frozen"], merged["merged_into_id"]) == (True, supplies["id"])
    assert _row(engine, "6030")["merged_into_id"] is None
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert conn.execute(select(func.count()).select_from(m.ledger_entry).where(
            m.ledger_entry.c.account_id == travel["id"])).scalar_one() == 1
        assert ledger.verify_chain(conn, ctx.company_id) is None
        audit = conn.execute(select(m.audit_log.c.document_id).where(
            m.audit_log.c.action == "merge_accounts")).scalars().all()
    assert sorted(audit) == sorted([travel["id"], supplies["id"]])
    assert _postings(engine) == before
    out = _refused(engine, "record_journal", {"date": DAY, "lines": [{"account": "6020", "debit": "5.00"},
                                                                     {"account": "1100", "credit": "5.00"}]})
    assert out["code"] == "frozen_account"


def test_merge_refusals(engine):
    _seed(engine)
    out = _refused(engine, "merge_accounts", {"source": "6020", "target": "1100"})
    assert out["code"] == "merge_root_mismatch"
    assert out["text"] == "6020 Travel is expense and 1100 Bank is asset; only same-root accounts merge."
    _done(engine, "change_account", {"account": "6010", "archived": True})
    out = _refused(engine, "merge_accounts", {"source": "6020", "target": "6010"})
    assert (out["code"], out["text"]) == ("target_not_live", "6010 Fuel is archived or merged; pick a live account.")
    out = _refused(engine, "merge_accounts", {"source": "6020", "target": "6020"})
    assert (out["code"], out["text"]) == ("same_account", "Source and target are the same account.")
    out = _refused(engine, "merge_accounts", {"source": "6000", "target": "6020"})
    assert (out["code"], out["text"]) == ("merge_group", "6000 Expenses is a group account, and only leaf "
                                          "accounts merge: merge each account under it instead.")
    out = _refused(engine, "merge_accounts", {"source": "6020", "target": "6000"})
    assert (out["code"], out["text"]) == ("merge_group", "6000 Expenses is a group account, and only leaf "
                                          "accounts merge: to put 6020 Travel under it, change 6020 Travel's "
                                          "parent group instead.")
    out = _refused(engine, "merge_accounts", {"source": "6020", "target": "5200"})
    assert out["code"] == "merge_role_mismatch"
    assert out["text"] == ("6020 Travel and 5200 Stock Adjustment hold different roles; "
                           "only same-role accounts merge.")
    out = _refused(engine, "merge_accounts", {"source": "6830", "target": "6030"})
    assert out["code"] == "account_number_fixed"
    assert out["text"] == "6830 Bad Debt Expense keeps its number: the books find it by that number."
    # 1200 holds a role only one live account may hold, so no live account of its role can take it
    assert _refused(engine, "merge_accounts", {"source": "1200", "target": "1100"})["code"] == "merge_role_mismatch"
    # 2100 is the only live payable account: no merge leaves the payable role without a live holder
    _done(engine, "add_account", {"name": "Old payables", "parent": "2000", "number": "2150"})
    assert _refused(engine, "merge_accounts", {"source": "2100", "target": "2150"})["code"] == "merge_role_mismatch"
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        try:
            accounts.check_not_last_of_role(ctx, _row(engine, "2100"))
        except Refusal as refusal:
            assert refusal.code == "last_role_account"
        else:
            raise AssertionError("the only payable account passed the last-holder check")
    _done(engine, "merge_accounts", {"source": "6020", "target": "6030"})
    out = _refused(engine, "merge_accounts", {"source": "6020", "target": "6100"})
    assert (out["code"], out["text"]) == ("account_merged",
                                          "6020 Travel is merged into 6030 Supplies; it stays archived.")

    _done(engine, "add_account", {"name": "Shop stock", "parent": "1000", "number": "1310"})
    _done(engine, "change_account", {"account": "1310", "role": "stock"})
    with engine.begin() as conn:
        stock.create_warehouse(company_ctx(conn), "Main Warehouse", _row(engine, "1310")["id"])
    out = _refused(engine, "merge_accounts", {"source": "1310", "target": "1300"})
    assert out["code"] == "account_in_use"
    assert out["text"] == ("1310 Shop stock is the stock account of Main Warehouse. "
                           "Change that first; nothing was changed.")
    assert _refused(engine, "change_account", {"account": "1310", "archived": True})["code"] == "account_in_use"
    assert _row(engine, "1310")["frozen"] is False


def test_merge_chain_ends_on_the_last_target(engine):
    _seed(engine)
    _journal(engine, "6010", "30.00")
    fuel, travel, supplies = _row(engine, "6010"), _row(engine, "6020"), _row(engine, "6030")
    _done(engine, "merge_accounts", {"source": "6010", "target": "6020"})
    card = _card(engine, "merge_accounts", {"source": "6020", "target": "6030"})
    assert _rows(card) == [("Source", "6020 Travel, 480.00"), ("Target", "6030 Supplies, 120.00"),
                           ("Result", "6030 Supplies will show 600.00")]
    _done(engine, "merge_accounts", {"source": "6020", "target": "6030"})
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert accounts.merged_ids(ctx, supplies["id"]) == [supplies["id"], travel["id"], fuel["id"]]
        assert accounts.merged_ids(ctx, travel["id"]) == [travel["id"], fuel["id"]]
    listed = _read(engine, "list_transactions", {"account": "6030", "period": {"kind": "year", "year": 2026}})
    assert listed["data"]["closing"] == "600.00"
    assert [row["balance"] for row in listed["data"]["rows"]] == ["450.00", "570.00", "600.00"]
    assert _read(engine, "list_transactions", {"account": "6020", "period": {"kind": "year", "year": 2026}})[
        "data"]["closing"] == "480.00"
    lines = _read(engine, "list_accounts", {"group": "6000"})["text"].split("\n")
    assert "  6010 Fuel (frozen) (merged into 6020)" in lines
    assert "  6020 Travel (frozen) (merged into 6030)" in lines


def test_a_posting_between_card_and_approval_supersedes(engine):
    _seed(engine)
    owner = door.person(engine)
    card = door.act(engine, "merge_accounts", {"source": "6020", "target": "6030"}, owner)
    assert card["kind"] == "card", card
    _journal(engine, "6030", "20.00")
    again = door.approve(engine, card["card_id"], card["digest"], owner)
    assert again["kind"] == "card", again
    assert _rows(again)[-1] == ("Result", "6030 Supplies will show 590.00")
    assert _row(engine, "6020")["merged_into_id"] is None
    done = door.approve(engine, again["card_id"], again["digest"], owner)
    assert done["kind"] == "posted", done
    assert _row(engine, "6020")["merged_into_id"] == _row(engine, "6030")["id"]


def _profit_rows(engine):
    with engine.connect() as conn:
        result = profit.run(company_ctx(conn), Period(date(2026, 1, 1), date(2026, 12, 31), "2026"), None, None)
    return {row.label: row.value for row in result.rows}


def _post(engine, account_id, amount, voucher_type="journal"):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        ledger.lock_chain(ctx)
        ledger.post(ctx, date(2026, 10, 20), voucher_type, new_id(), [
            ledger.Line(account_id, debit=Decimal(amount)),
            ledger.Line(ledger.account_by_number(ctx, "1100")["id"], credit=Decimal(amount))])


def _stock_view(engine) -> str:
    return _read(engine, "stock_vs_books", {})["text"]


def test_each_reader_counts_merged_lines_on_the_target(engine):
    owner = door.person(engine)
    for action, fields in (("add_dimension_kind", {"name": "Department"}),
                           ("add_dimension_value", {"kind": "Department", "name": "Ops"})):
        card = door.act(engine, action, fields, owner)
        assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    _seed(engine, tags={"Department": "Ops"})
    # a second stock account, a tax account and a provider clearing account, each with lines of its own
    _done(engine, "add_account", {"name": "Shop stock", "parent": "1000", "number": "1310"})
    _done(engine, "change_account", {"account": "1310", "role": "stock"})
    _post(engine, _row(engine, "1310")["id"], "50.00")
    with engine.begin() as conn:
        stock.create_warehouse(company_ctx(conn), "Main Warehouse", _row(engine, "1300")["id"])
    tax_account = _done(engine, "add_tax_rate", {"name": "VAT", "rate": "6"})["data"]["account"]
    _done(engine, "record_tax_payment", {"tax": "VAT", "amount": "50.00", "account": "1100"})
    _done(engine, "add_account", {"name": "Old VAT", "parent": "2000", "number": "2290"})
    _post(engine, _row(engine, "2290")["id"], "20.00", voucher_type="tax_payment")
    _done(engine, "add_account", {"name": "Card clearing", "parent": "1000", "number": "1197"})
    _done(engine, "add_account", {"name": "Old card clearing", "parent": "1000", "number": "1198"})
    _post(engine, _row(engine, "1197")["id"], "15.00")
    _post(engine, _row(engine, "1198")["id"], "5.00")
    _done(engine, "add_account", {"name": "Other sales", "parent": "4000", "number": "4150"})
    _post(engine, _row(engine, "4150")["id"], "25.00")

    def receivables_payables_stock():
        with engine.connect() as conn:
            ctx = company_ctx(conn)
            out = [sum((ledger.balance(ctx, r["id"], date.max) for r in conn.execute(select(m.account).where(
                m.account.c.company_id == ctx.company_id, m.account.c.account_type == role)).mappings()),
                Decimal(0)) for role in ("receivable", "payable", "stock")]
        return out

    held = receivables_payables_stock()
    before_profit = _profit_rows(engine)
    assert "Main Warehouse: ledger 0.00 USD" in _stock_view(engine)
    with engine.connect() as conn:
        assert [o.to_office for o in owed_by_tax(company_ctx(conn)) if o.name == "VAT"] == [Decimal("50.00")]

    _done(engine, "merge_accounts", {"source": "6020", "target": "6030"})
    _done(engine, "merge_accounts", {"source": "1310", "target": "1300"})
    _done(engine, "merge_accounts", {"source": "2290", "target": tax_account})
    _done(engine, "merge_accounts", {"source": "1198", "target": "1197"})
    _done(engine, "merge_accounts", {"source": "4150", "target": "4120"})

    listed = _read(engine, "list_transactions", {"account": "6030", "period": {"kind": "year", "year": 2026}})
    assert listed["data"]["closing"] == "570.00"
    assert [row["balance"] for row in listed["data"]["rows"]] == ["450.00", "570.00"]
    assert _profit_rows(engine)["Sales"] == before_profit["Sales"] - Decimal("25.00")
    tagged = _read(engine, "list_tagged_lines", {"account": "6030"})
    assert tagged["data"]["count"] == 2
    assert sorted(line["debit"] for line in tagged["data"]["lines"]) == ["120.00", "450.00"]
    assert "Main Warehouse: ledger 50.00 USD" in _stock_view(engine)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert [o.to_office for o in owed_by_tax(ctx) if o.name == "VAT"] == [Decimal("70.00")]
        assert _Check(ctx).account_balances(_row(engine, "1197")["id"]) == {"USD": Decimal("20.00")}
        # the inventory account counts its merged source: 50.00 in the ledger against no stock on hand
        assert [p for p in stock.verify_stock(ctx) if "holds" in p] == [
            f"inventory account {_row(engine, '1300')['id']} holds 50.00, its warehouses 0"]
    lines = _read(engine, "list_accounts", {"group": "6000"})["text"].split("\n")
    assert "  6020 Travel (frozen) (merged into 6030)" in lines
    assert "  6030 Supplies" in lines
    assert receivables_payables_stock() == held
