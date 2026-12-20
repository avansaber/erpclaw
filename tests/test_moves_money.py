"""The money flag is checked both ways, not trusted. A write that says it moves no money: its own scenario, drafted
and approved through the real card path, shows no amounts in its card's books section and leaves every money table
except the statement drafts unchanged. A write that says it moves money: its MONEY_SCENARIOS case posts at least one
ledger line. Moves money means posts to the ledger: amounts elsewhere on the card only inform the owner, and a draft
statement, its lines, a proposed link and a reconcile checkpoint are not postings. The snapshot comes from the schema:
every table of the books with a money column, and the ledger heads by name; the gate skips the draft tables for every
action, and a no-money scenario may skip whole the document tables its write exists to store (NO_MONEY_UPDATES with
no columns), never the ledger or a never-exempt table. A scenario lives in its plugin's tests
(tests/<plugin>/scenarios.py, NO_MONEY_SCENARIOS or MONEY_SCENARIOS), and a write without its case fails here."""
from __future__ import annotations

import dataclasses
import importlib.util
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Literal

import pytest
from sqlalchemy import select, update

from erpclaw_core import approvals, backup as bk, models as m
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, moves_money
from erpclaw_core.db import Money, MoneyText
from erpclaw_core.plugins import REGISTRY
from service_plugins import install  # tests/ is on the path
from test_plugins import plug
from conftest import empty_books


TESTS = Path(__file__).resolve().parent
# the ledger tables that hold no money column of their own, named, never inferred: a posting's header (its amounts are in
# ledger_entry) and each ledger head (a hash and a count)
LEDGER_NAMED = ("posting", "posting_chain_head", "stock_head")
# the tables that hold no amount but drive later postings, named, never inferred: the link of an invoice line to its
# delivery line (the credit note's stock part and the undelivered lines read it), so a change to it moves money later
VALUE_LINKS = ("sales_invoice_delivery",)
# the tables a draft statement lives in, named, never inferred: storing a draft, its lines, a proposed link or a
# reconcile checkpoint posts nothing, so the gate skips these for every action. No action is named as an exception.
DRAFT_TABLES = ("bank_statement", "bank_statement_line", "bank_line_link", "bank_reconcile_run")


def money_snapshot(engine, leave_out=None) -> dict[str, list[str]]:
    """Omit only columns declared by the write under test, so its non-money changes can pass.

    Ledger-named tables stay whole, and without exclusions every row stays whole. A table declared with no
    columns (None) is left out whole: the write's own document rows, which it exists to store; the ledger, its
    heads and every never-exempt table are still compared whole.
    """
    with engine.connect() as conn:
        tables = [t for t in bk.books_tables(conn)
                  if t.name in LEDGER_NAMED or t.name in VALUE_LINKS
                  or any(isinstance(c.type, (Money, MoneyText)) for c in t.columns)]
        snapshot = {}
        for table in tables:
            if (leave_out or {}).get(table.name, ()) is None and table.name in leave_out \
                    and table.name not in LEDGER_NAMED and table.name not in NEVER_EXEMPT:
                continue
            excluded = ((leave_out or {}).get(table.name) or ()) if table.name not in LEDGER_NAMED else ()
            rows = (json.loads(line) for line in bk._dump(conn, table))
            snapshot[table.name] = [json.dumps({k: v for k, v in row.items() if k not in excluded},
                                               separators=(",", ":"), ensure_ascii=False) for row in rows]
        return snapshot


# a removed draft posted nothing: deleting a draft document takes its own rows, and the gate accepts their removal.
# The draft is the status value, named; a voucher reference is the column, named, that holds a voucher's id (tax_line).
DRAFT = "draft"
VOUCHER_REFERENCES = ("voucher_id",)
# the sales stock-cost tables: what moved at what cost, named so a removed row is never a draft's removal
COST_TABLES = ("sales_invoice_issue", "sales_delivery_line", "sales_credit_note_return")
# the tables whose removed rows are never accepted, whatever their status, named, never inferred: the ledger and its
# heads, payables, receivables, bank, stock and allocations
NEVER_EXEMPT = (*LEDGER_NAMED, "ledger_entry",
                "supplier_payable", "customer_opening_receivable",
                "bank_account_detail", "bank_statement", "bank_statement_line", "bank_line_link", "bank_reconcile_run",
                "stock_goods_received", "stock_item", "stock_layer", "stock_layer_take", "stock_ledger_entry",
                "stock_voucher", "stock_voucher_line", "stock_warehouse",
                "customer_opening_allocation", "sales_payment_allocation", "sales_refund_allocation",
                "supplier_payment_allocation", *COST_TABLES)


def _removed_drafts_left_out(engine, before: dict[str, list[str]], after: dict[str, list[str]]) -> dict[str, list[str]]:
    """`before` without the rows the write removed that, in `before`, were a draft or belonged to one.

    A row is left out only when its primary key is gone from `after` and, in `before`, its status was the draft, or
    a foreign key or a voucher reference of it named a row whose status was the draft. A changed or added row stays
    to be compared, and a table of NEVER_EXEMPT keeps every row."""
    with engine.connect() as conn:
        tables = {t.name: t for t in bk.books_tables(conn)}
    rows = {name: [json.loads(line) for line in lines] for name, lines in before.items()}
    drafts = {name: [r for r in found if r.get("status") == DRAFT] for name, found in rows.items()}
    draft_ids = {(r.get("company_id"), r["id"]) for found in drafts.values() for r in found if r.get("id")}

    def belongs_to_draft(table, row) -> bool:
        if row.get("status") == DRAFT:
            return True
        if any((row.get("company_id"), row[c]) in draft_ids for c in VOUCHER_REFERENCES if row.get(c)):
            return True
        for fk in table.foreign_key_constraints:
            key = tuple(row.get(e.parent.name) for e in fk.elements)
            parents = {tuple(p.get(e.column.name) for e in fk.elements) for p in drafts.get(fk.referred_table.name, ())}
            if None not in key and key in parents:
                return True
        return False

    kept = {}
    for name, lines in before.items():
        table = tables.get(name)
        pk = [c.name for c in table.primary_key.columns] if table is not None else []
        if name in NEVER_EXEMPT or not pk:
            kept[name] = lines
            continue
        remaining = {tuple(r.get(c) for c in pk) for r in map(json.loads, after.get(name, []))}
        kept[name] = [line for line, row in zip(lines, rows[name])
                      if not (all(c in row for c in pk) and tuple(row[c] for c in pk) not in remaining
                              and belongs_to_draft(table, row))]
    return kept


def no_money_snapshot(engine, leave_out=None) -> dict[str, list[str]]:
    """The money snapshot the no-money gate compares: every money table and head, except the statement drafts."""
    return {name: rows for name, rows in money_snapshot(engine, leave_out=leave_out).items()
            if name not in DRAFT_TABLES}


def approve_leaves_money(engine, contract: Contract, args: dict, owner_words: str = "") -> None:
    """Draft the card through the real path, approve it, and require no posting: the card's books section carries
    no amounts, and every money table except the statement drafts is unchanged, but for the rows of a draft it
    removed (`_removed_drafts_left_out`)."""
    leave_out = _scenario_updates().get(contract.name, {})
    before = no_money_snapshot(engine, leave_out=leave_out)
    assert before["posting"] and before["ledger_entry"], "an empty ledger cannot show a write left it unchanged"
    card = approvals.propose(engine, contract, args, owner_words=owner_words or None)
    assert card.status == "card", (card.status, card.text)
    books_amounts = [a for a in card.card["amounts"] if a["where"] == "books"]
    assert books_amounts == [], f"{contract.name} says it moves no money, and its card's books section shows amounts"
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    after = no_money_snapshot(engine, leave_out=leave_out)
    before = _removed_drafts_left_out(engine, before, after)
    changed = sorted(n for n in set(before) | set(after) if before.get(n) != after.get(n))
    assert not changed, f"{contract.name} says it moves no money, and it changed {changed}"


def approve_posts_a_ledger_line(engine, contract: Contract, args: dict, owner_words: str = "") -> None:
    """Draft the card through the real path, approve it, and require a posting: the ledger grows by a line."""
    card = approvals.propose(engine, contract, args, owner_words=owner_words or None)
    assert card.status == "card", (card.status, card.text)
    with engine.connect() as conn:
        before = conn.execute(select(m.ledger_entry)).scalars().all()
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    with engine.connect() as conn:
        after = conn.execute(select(m.ledger_entry)).scalars().all()
    assert len(after) > len(before), \
        f"{contract.name} says it moves money, and its approval posted no ledger line"


def _scenario_data(attribute) -> dict:
    found = {}
    for path in sorted(TESTS.glob("*/scenarios.py")):
        spec = importlib.util.spec_from_file_location(f"scenarios_{path.parent.name}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        found.update(getattr(module, attribute, {}))
    return found


def _scenarios() -> dict:
    return _scenario_data("NO_MONEY_SCENARIOS")


def _scenario_updates() -> dict:
    return _scenario_data("NO_MONEY_UPDATES")


def _money_scenarios() -> dict:
    return _scenario_data("MONEY_SCENARIOS")


NO_MONEY = sorted(c.name for c in REGISTRY.contracts.values() if c.effect != "read" and not moves_money(c)) \
    if REGISTRY.contracts else []
MONEY = sorted(c.name for c in REGISTRY.contracts.values() if c.effect != "read" and moves_money(c)) \
    if REGISTRY.contracts else []

# the writes that store a document, a schedule, a send or an item and post nothing
NONPOSTING = ("add_item", "create_estimate", "change_estimate", "create_sales_order",
              "create_recurring_invoice", "change_recurring_invoice",
              "send_due_reminders", "send_payment_reminder",
              "cancel_sales_order", "change_sales_order", "set_item_price",
              "create_purchase_order", "change_purchase_order", "order_from_proposals",
              "import_movein_items", "import_movein_open_order", "import_movein_open_purchase_order",
              "plan_stock_count")


def test_every_write_that_moves_no_money_has_its_scenario():
    assert set(NO_MONEY) == set(_scenarios()), "a write that says it moves no money needs NO_MONEY_SCENARIOS"


def test_every_write_that_moves_money_has_its_scenario():
    assert set(MONEY) == set(_money_scenarios()), "a write that says it moves money needs MONEY_SCENARIOS"


def test_the_nonposting_writes_say_they_move_no_money():
    for name in NONPOSTING:
        assert not moves_money(REGISTRY.contracts[name]), f"{name} says it moves money"
        assert name in _scenarios(), f"{name} has no NO_MONEY_SCENARIOS case"
        assert name not in _money_scenarios(), f"{name} still has a MONEY_SCENARIOS case"


@pytest.mark.parametrize("name", MONEY)
def test_every_write_that_moves_money_posts_a_ledger_line(request, engine, name):
    args, words = _money_scenarios()[name](request, engine)
    approve_posts_a_ledger_line(engine, REGISTRY.contracts[name], args, words)


@pytest.mark.parametrize("name", NO_MONEY)
def test_a_write_that_says_it_moves_no_money_leaves_the_money_unchanged(request, engine, name):
    if name in ("add_person", "change_person", "remove_person") and engine.dialect.name == "sqlite":
        pytest.skip("a second person; SQLite books are single-person")
    if name == "set_up_company":
        return approve_setup_leaves_global_money(request, engine)
    args, words = _scenarios()[name](request, engine)
    approve_leaves_money(engine, REGISTRY.contracts[name], args, words)


def test_the_snapshot_holds_the_ledger_its_documents_and_the_heads(engine):
    names = set(money_snapshot(engine))
    assert {"posting", "ledger_entry", "posting_chain_head", "sales_invoice"} <= names


# --- planted writes that say they move no money --------------------------------------------------------------------

class _Act(Input):
    act: Literal["nothing", "post", "head", "item_rate", "item_unit", "payment_status",
                 "issue_cost", "delivery_cost", "credit_return_cost"]
    target: str = ""


def _preview(ctx, inp) -> Preview:
    sh = Shown(ctx.currency)
    sh.title("Planted change")
    return Preview(sh.card(), "t")


def _commit(ctx, inp: _Act, key: str) -> Result:
    if inp.act == "post":
        from erpclaw_core import ledger

        a, b = ctx.conn.execute(select(m.account.c.id).where(  # two plain accounts: no party needed
            m.account.c.company_id == ctx.company_id, m.account.c.is_group.is_(False),
            m.account.c.account_type.not_in(("receivable", "payable"))).order_by(m.account.c.number).limit(2)).scalars()
        ledger.post(ctx, ctx.today, "journal", key,
                    [ledger.Line(a, debit=Decimal("1")), ledger.Line(b, credit=Decimal("1"))])
    elif inp.act == "head":
        ctx.conn.execute(update(m.posting_chain_head).where(m.posting_chain_head.c.company_id == ctx.company_id)
                         .values(last_hash="0" * 64))
    elif inp.act == "item_rate":
        ctx.conn.execute(update(m.item).where(m.item.c.name == "Copper Wire").values(standard_rate=Decimal("123.45")))
    elif inp.act == "item_unit":
        ctx.conn.execute(update(m.item).where(m.item.c.name == "Copper Wire").values(unit="planted"))
    elif inp.act == "payment_status":
        from erpclaw_sales.tables import payment

        result = ctx.conn.execute(update(payment).where(payment.c.company_id == ctx.company_id,
                                  payment.c.status == "submitted").values(status="cancelled"))
        assert result.rowcount > 0
    elif inp.act in ("issue_cost", "delivery_cost", "credit_return_cost"):
        # the cost tables are append-only: a planted write inserts a second row at a planted cost
        from erpclaw_core.common import new_id
        from erpclaw_sales import tables as t

        table = {"issue_cost": t.invoice_issue, "delivery_cost": t.delivery_line,
                 "credit_return_cost": t.credit_note_return}[inp.act]
        row = dict(ctx.conn.execute(select(table).where(table.c.id == inp.target)).mappings().one())
        row["id"], row["cost"] = new_id(), Decimal("9.99")
        if inp.act == "issue_cost":  # one issue per invoice line: the copy needs its own line
            line = dict(ctx.conn.execute(select(t.invoice_line).where(
                t.invoice_line.c.id == row["invoice_line_id"])).mappings().one())
            line["id"], line["line_no"] = new_id(), 99
            ctx.conn.execute(t.invoice_line.insert().values(**line))
            row["invoice_line_id"] = line["id"]
        ctx.conn.execute(table.insert().values(**row))
    return Result("Done.")


PLANTED = WriteContract("nomoney_change", "nomoney", "write", "Planted.", _Act, preview=_preview, commit=_commit,
                        find_by_operation_key=lambda ctx, key: None, read_set=lambda ctx, inp: [],
                        moves_money=False)


@pytest.fixture
def planted(engine, monkeypatch):
    install(monkeypatch, engine, plug("nomoney", contracts=[PLANTED]))
    updates = {**_scenario_updates(), "nomoney_change": _scenario_updates()["change_item"]}
    monkeypatch.setattr(sys.modules[__name__], "_scenario_updates", lambda: updates)
    return REGISTRY.contracts["nomoney_change"]


def test_a_write_that_changes_nothing_passes(engine, planted):
    approve_leaves_money(engine, planted, {"act": "nothing"})


@pytest.mark.parametrize("act, table", [("post", "posting"), ("head", "posting_chain_head")])
def test_a_write_that_says_it_moves_no_money_and_writes_the_ledger_fails(engine, planted, act, table):
    with pytest.raises(AssertionError, match=table):
        approve_leaves_money(engine, planted, {"act": act})


@pytest.mark.parametrize("act", ["item_rate", "item_unit"])
def test_a_write_that_changes_item_money_or_ungranted_column_fails(engine, planted, act):
    with pytest.raises(AssertionError, match="item"):
        approve_leaves_money(engine, planted, {"act": act})


def _plant_cost_rows(engine) -> dict[str, str]:
    """One row in each sales stock-cost table, with the documents it belongs to; returns the row ids."""
    from datetime import date, datetime, timezone

    from erpclaw_core.common import new_id
    from erpclaw_sales import tables as t

    ids = {"issue_cost": new_id(), "delivery_cost": new_id(), "credit_return_cost": new_id()}
    with engine.begin() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        customer = conn.execute(select(m.party.c.id).where(m.party.c.name == "Hooli")).scalar_one()
        item = conn.execute(select(m.item.c.id).where(m.item.c.name == "Copper Wire")).scalar_one()
        invoice_id, line_id = new_id(), new_id()
        conn.execute(t.invoice.insert().values(
            id=invoice_id, company_id=company, number="PLANT-INV-1", customer_id=customer,
            posting_date=date(2026, 10, 26), due_date=date(2026, 10, 26),
            currency="USD", total=Decimal("10.00"), outstanding=Decimal("0.00"), functional_currency="USD",
            functional_total=Decimal("10.00"), functional_outstanding=Decimal("0.00"), status="draft",
            created_at=datetime.now(timezone.utc)))
        conn.execute(t.invoice_line.insert().values(
            id=line_id, company_id=company, invoice_id=invoice_id, currency="USD", item_id=item,
            quantity=Decimal("1"), rate=Decimal("10.00"), amount=Decimal("10.00"), line_no=1))
        conn.execute(t.invoice_issue.insert().values(
            id=ids["issue_cost"], company_id=company, invoice_line_id=line_id, currency="USD",
            warehouse_id="planted-warehouse", quantity=Decimal("1"), cost=Decimal("5.00"),
            stock_entry_id="planted-entry", stock_line=1))
        order_id, order_line_id, delivery_id = new_id(), new_id(), new_id()
        conn.execute(t.order.insert().values(
            id=order_id, company_id=company, number="PLANT-ORD-1", customer_id=customer,
            posting_date=date(2026, 10, 26), delivery_date=date(2026, 10, 26), currency="USD",
            total=Decimal("10.00"), status="submitted", created_at=datetime.now(timezone.utc)))
        conn.execute(t.order_line.insert().values(
            id=order_line_id, company_id=company, order_id=order_id, currency="USD", line_no=1,
            item_id=item, quantity=Decimal("1"), rate=Decimal("10.00"), amount=Decimal("10.00")))
        conn.execute(t.delivery.insert().values(
            id=delivery_id, company_id=company, number="PLANT-DEL-1", order_id=order_id,
            posting_date=date(2026, 10, 26), created_at=datetime.now(timezone.utc)))
        conn.execute(t.delivery_line.insert().values(
            id=ids["delivery_cost"], company_id=company, delivery_id=delivery_id,
            order_line_id=order_line_id, currency="USD", warehouse_id=None, quantity=Decimal("1"),
            cost=Decimal("5.00"), stock_entry_id=None, stock_line=None))
        note_id, note_line_id = new_id(), new_id()
        conn.execute(t.credit_note.insert().values(
            id=note_id, company_id=company, number="PLANT-CN-1", invoice_id=invoice_id,
            customer_id=customer, posting_date=date(2026, 10, 26), currency="USD",
            total=Decimal("5.00"), created_at=datetime.now(timezone.utc)))
        conn.execute(t.credit_note_line.insert().values(
            id=note_line_id, company_id=company, credit_note_id=note_id, currency="USD", line_no=1,
            invoice_line_id=line_id, item_id=item, quantity=Decimal("1"), rate=Decimal("5.00"), amount=Decimal("5.00")))
        conn.execute(t.credit_note_return.insert().values(
            id=ids["credit_return_cost"], company_id=company, credit_note_line_id=note_line_id,
            currency="USD", original_voucher_type="planted", original_voucher_id=new_id(),
            original_line=1, warehouse_id="planted-warehouse", quantity=Decimal("1"), cost=Decimal("5.00"),
            stock_entry_id="planted-entry"))
    return ids


@pytest.mark.parametrize("act, table", [("issue_cost", "sales_invoice_issue"),
                                        ("delivery_cost", "sales_delivery_line"),
                                        ("credit_return_cost", "sales_credit_note_return")])
def test_a_write_that_says_it_moves_no_money_and_writes_a_cost_table_fails(engine, planted, act, table):
    assert set(COST_TABLES) <= set(NEVER_EXEMPT), "the cost tables are never exempt from the gate"
    ids = _plant_cost_rows(engine)
    with pytest.raises(AssertionError, match=table):
        approve_leaves_money(engine, planted, {"act": act, "target": ids[act]})


def test_item_rename_does_not_change_money_snapshot(request, engine):
    args, words = _scenarios()["change_item"](request, engine)
    leave_out = _scenario_updates()["change_item"]
    before = money_snapshot(engine, leave_out=leave_out)
    whole_before = money_snapshot(engine)
    approve_leaves_money(engine, REGISTRY.contracts["change_item"], args, words)
    assert money_snapshot(engine, leave_out=leave_out) == before
    assert money_snapshot(engine)["item"] != whole_before["item"]
    with engine.connect() as conn:
        assert conn.execute(select(m.item.c.name).where(m.item.c.name == args["name"])).scalar_one() == args["name"]


def test_a_write_that_says_it_moves_no_money_and_issues_stock_fails(engine, monkeypatch):
    sys.path.insert(0, str(TESTS / "stock"))
    import stock_fixtures as sf

    install(monkeypatch, engine, sf.consumer())
    real = REGISTRY.contracts[sf.FIXTURE_WRITE.name]
    dressed = WriteContract(**{f.name: getattr(real, f.name) for f in dataclasses.fields(Contract)},
                            moves_money=False)
    monkeypatch.setitem(REGISTRY.contracts, real.name, dressed)
    case = sf.load(sf.FIXTURES / "demo_books_issue_copper_wire_issue.json")
    books = sf.Books(engine, case)
    if books.engine is not engine:
        install(monkeypatch, books.engine, sf.consumer())
    with books.engine.connect() as conn:
        assert {"stock_ledger_entry", "stock_head"} <= {t.name for t in bk.books_tables(conn)}
    before = money_snapshot(books.engine)
    books.call(case["service"], case["input"], write=True)
    after = money_snapshot(books.engine)
    assert before["stock_ledger_entry"] != after["stock_ledger_entry"]
    assert "stock_head" in after


def approve_setup_leaves_global_money(request, engine):
    """Set up fresh company B while preserving every company's money, including A's populated ledger."""
    args, words = _scenarios()["set_up_company"](request, engine)
    with engine.connect() as conn:
        company = conn.execute(select(m.company.c.id).where(m.company.c.status == "pending")).scalar_one()
        assert conn.execute(select(m.posting.c.id).where(m.posting.c.company_id != company)).first()
        assert conn.execute(select(m.ledger_entry.c.id).where(m.ledger_entry.c.company_id != company)).first()
        assert conn.execute(select(m.posting.c.id).where(m.posting.c.company_id == company)).first() is None
    # money_snapshot/_dump read every row globally, without a company filter; the gate skips the draft tables.
    before = no_money_snapshot(engine)
    assert before["posting"] and before["ledger_entry"], "an empty ledger cannot show a write left it unchanged"
    card = approvals.propose(engine, REGISTRY.contracts["set_up_company"], args, company_id=company, owner_words=words)
    assert card.status == "card", (card.status, card.text)
    books_amounts = [a for a in card.card["amounts"] if a["where"] == "books"]
    assert books_amounts == [], "set_up_company says it moves no money, and its card's books section shows amounts"
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    after = no_money_snapshot(engine)
    assert before == after, "setting up company B changed the global money snapshot"
    with engine.connect() as conn:
        row = conn.execute(select(m.company).where(m.company.c.id == company)).mappings().one()
        assert (row["status"], row["name"], row["functional_currency"], row["date_order"]) == (
            "ready", args["name"], "USD", args["date_order"])
        assert len(conn.execute(select(m.fiscal_period.c.id).where(m.fiscal_period.c.company_id == company)).all()) == 24
