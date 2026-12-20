"""Work centers and operations, and the operations of a bill of materials priced at today's rates, through the door.

The masters are saved, changed, archived and listed by card, with their refusals: a duplicate name, an account that
is a group, frozen, not an expense or a cost-of-goods-sold account, an operation with no work center or an unknown
one, and minutes that are not a number above zero. Each revision stores its operations with their work center,
minutes and fixed-time flag, never a rate; the read prices each one at today's rate, rate times minutes over 60,
rounded once, and a fixed-time operation once per order. Nothing posts and no stock moves."""
from __future__ import annotations

import secrets

import pytest
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from conftest import PG_URL
from erpclaw_core import backup as bk, door, models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.db import make_engine
from erpclaw_manufacturing import tables as t
from erpclaw_stock import service as stock
from erpclaw_stock import tables as st

MAIN = "Main Warehouse"
ITEMS = ("Finished", "Part-A", "Part-B")
ACCOUNTS = (("6400", "Press Cost"), ("6410", "Assembly Cost"))
PARTS = [{"component": "Part-A", "qty": "2"}, {"component": "Part-B", "qty": "1"}]


class Shop:
    """The demo books (USD) with Main Warehouse, the stock items Finished, Part-A and Part-B, and the expense
    accounts 6400 Press Cost and 6410 Assembly Cost added by card; the owner at the door."""

    def __init__(self, engine):
        self.engine = engine
        self.owner = door.person(engine)
        with engine.begin() as conn:
            ctx = company_ctx(conn)
            assert ctx.currency == "USD"
            self.company = ctx.company_id
            stock.create_warehouse(ctx, MAIN, default=True)
            for name in ITEMS:
                item = new_id()
                conn.execute(m.item.insert().values(id=item, company_id=ctx.company_id, name=name, unit="unit",
                                                    standard_rate="1"))
                stock.make_stock_item(ctx, item, "fifo")
        for number, name in ACCOUNTS:
            self.play("add_account", name=name, parent="6000", number=number)

    def act(self, action: str, **fields) -> dict:
        return door.act(self.engine, action, fields, self.owner)

    def card(self, action: str, **fields) -> dict:
        card = self.act(action, **fields)
        assert card["kind"] == "card", card
        return card

    def approve(self, card: dict) -> dict:
        posted = door.approve(self.engine, card["card_id"], card["digest"], self.owner)
        assert posted["kind"] == "posted", posted
        return posted

    def play(self, action: str, **fields) -> dict:
        return self.approve(self.card(action, **fields))

    def refused(self, action: str, code: str, words: str, **fields) -> dict:
        out = self.act(action, **fields)
        assert out["kind"] == "refusal", out
        assert (out["code"], out["text"]) == (code, words)
        return out

    def read(self, action: str, **fields) -> dict:
        out = self.act(action, **fields)
        assert out["kind"] == "read", out
        return out

    @staticmethod
    def rows(card: dict, label: str) -> list[str]:
        return [row["value"] for row in card["rows"] if row["label"] == label]

    def masters(self) -> None:
        """Press at 60.00 an hour on 6400 and Assembly at 90.00 on 6410; Cut on Press for 30 minutes and Weld on
        Assembly for 20."""
        self.play("add_work_center", name="Press", hour_rate="60.00", expense_account="6400")
        self.play("add_work_center", name="Assembly", hour_rate="90.00", expense_account="Assembly Cost")
        self.play("add_operation", name="Cut", work_center="Press", minutes="30")
        self.play("add_operation", name="Weld", work_center="Assembly", minutes="20")

    def count(self, table) -> int:
        with self.engine.connect() as conn:
            return conn.execute(select(func.count()).select_from(table)).scalar_one()

    def moves(self) -> tuple[int, int, int]:
        """The postings, ledger lines and stock entries in the books."""
        return self.count(m.posting), self.count(m.ledger_entry), self.count(st.entry)

    def ids(self, table) -> dict[str, str]:
        with self.engine.connect() as conn:
            return dict(conn.execute(select(table.c.name, table.c.id).where(table.c.company_id == self.company)).all())

    def stored(self, rev_id: str) -> list[tuple]:
        """The stored operation lines of a revision: sequence, operation, work center id, minutes, fixed-time."""
        x = t.bom_operation_line
        with self.engine.connect() as conn:
            return [tuple(r) for r in conn.execute(
                select(x.c.sequence, x.c.operation, x.c.work_center_id, x.c.minutes, x.c.fixed_time)
                .where(x.c.rev_id == rev_id).order_by(x.c.line_no))]


@pytest.fixture
def shop(engine):
    return Shop(engine)


def costs(read: dict) -> list[tuple[str, str, bool]]:
    return [(x["operation"], x["cost"], x["fixed_time"]) for x in read["data"]["operations"]]


def test_work_centers_and_operations_saved_listed_and_refused(shop):
    """Tests 1, 2, 3 and 4. Press (60.00 on 6400) and Assembly (90.00 on 6410) saved by card and listed with their
    rates, accounts and active flag (1); a second Press refused, in any case of letters, and still one Press (2); a
    group, a bank, a frozen and the cost-of-goods-sold account each refused on the save, naming the account, and the
    cost-of-goods-sold account on a change too (3); Cut on Press for 30 minutes and Weld on Assembly for 20 saved and
    listed, an operation with no work center, on an unknown one, with minutes not above zero or with a taken name
    refused (4)."""
    card = shop.card("add_work_center", name="Press", hour_rate="60", expense_account="6400")
    assert card["title"] == "Add a work center"
    assert shop.rows(card, "Hour rate") == ["60.00 USD an hour of machine and overhead cost"]
    assert shop.rows(card, "Expense account") == ["6400 Press Cost"]
    assert [b["amount"] for b in card["books"]] == [None]
    added = shop.approve(card)
    assert added["data"] == {"name": "Press", "hour_rate": "60.00", "account": "6400", "active": True}
    assert added["ledger"] == []
    shop.play("add_work_center", name="Assembly", hour_rate="90.00", expense_account="Assembly Cost")
    listed = shop.read("list_work_centers")
    assert listed["data"]["work_centers"] == [
        {"name": "Assembly", "hour_rate": "90.00", "account": "6410", "account_name": "Assembly Cost",
         "active": True},
        {"name": "Press", "hour_rate": "60.00", "account": "6400", "account_name": "Press Cost", "active": True}]
    assert listed["text"].splitlines() == [
        "Work centers (2).",
        "1. Assembly: 90.00 USD an hour, absorbed on 6410 Assembly Cost, active",
        "2. Press: 60.00 USD an hour, absorbed on 6400 Press Cost, active"]
    assert [(a["what"], a["of"], a["value"]) for a in listed["amounts"]] == [
        ("hour_rate", "Assembly", "90.00"), ("hour_rate", "Press", "60.00")]

    for said in ("Press", "press"):
        shop.refused("add_work_center", "mfg_duplicate_work_center", "A work center named Press already exists.",
                     name=said, hour_rate="75.00", expense_account="6400")
    shop.refused("change_work_center", "mfg_duplicate_work_center", "A work center named Press already exists.",
                 work_center="Assembly", name="PRESS")
    assert [w["name"] for w in shop.read("list_work_centers")["data"]["work_centers"]] == ["Assembly", "Press"]

    shop.play("add_account", name="Old Tooling", parent="6000", number="6420")
    with shop.engine.begin() as conn:
        conn.execute(update(m.account).where(m.account.c.company_id == shop.company, m.account.c.number == "6420")
                     .values(frozen=True))
    for account, code, words in (
            ("6000", "account_not_expense", "6000 Expenses is not a usable expense account."),
            ("1100", "account_not_expense", "1100 Bank is not a usable expense account."),
            ("6420", "account_not_expense", "6420 Old Tooling is not a usable expense account."),
            ("5100", "mfg_cogs_account",
             "5100 Cost of Goods Sold is a cost of goods sold account; a work center needs an expense account.")):
        shop.refused("add_work_center", code, words, name="Lathe", hour_rate="45.00", expense_account=account)
    shop.refused("change_work_center", "mfg_cogs_account",
                 "5100 Cost of Goods Sold is a cost of goods sold account; a work center needs an expense account.",
                 work_center="Press", expense_account="5100")
    shop.refused("add_work_center", "bad_amount", "The hour rate 60.005 is not a plain amount in USD.",
                 name="Lathe", hour_rate="60.005", expense_account="6400")
    assert shop.count(t.work_center) == 2

    card = shop.card("add_operation", name="Cut", work_center="Press", minutes="30")
    assert shop.rows(card, "Minutes") == ["30 for one unit"]
    assert shop.approve(card)["data"] == {"name": "Cut", "work_center": "Press", "minutes": "30"}
    shop.play("add_operation", name="Weld", work_center="assembly", minutes="20")
    operations = shop.read("list_operations")
    assert operations["data"]["operations"] == [{"name": "Cut", "work_center": "Press", "minutes": "30"},
                                                {"name": "Weld", "work_center": "Assembly", "minutes": "20"}]
    assert operations["text"].splitlines() == ["Operations (2).", "1. Cut: 30 minutes on Press",
                                               "2. Weld: 20 minutes on Assembly"]
    shop.refused("add_operation", "mfg_no_work_center", "An operation needs a work center.", name="Polish",
                 minutes="15")
    shop.refused("add_operation", "mfg_unknown_work_center", "No work center named Lathe.", name="Bend",
                 work_center="Lathe", minutes="15")
    for minutes in ("0", "-5", "ten", "0.00001", None):
        shop.refused("add_operation", "mfg_bad_minutes", "Minutes must be a number greater than zero.",
                     name="Bend", work_center="Press", **({} if minutes is None else {"minutes": minutes}))
    shop.refused("add_operation", "mfg_duplicate_operation", "An operation named Cut already exists.", name="cut",
                 work_center="Assembly", minutes="5")
    assert shop.count(t.operation_master) == 2


@pytest.mark.postgres_only("created databases")
def test_bom_operations_read_at_today_rate_and_post_nothing(shop, tmp_path):
    """Tests 5, 6, 7, 8 and 10. Finished from 2 Part-A and 1 Part-B with Cut (its saved Press and 30 minutes), Weld
    on Assembly for 20 and Setup on Press for 60 fixed-time: the read shows 30.00, 30.00 and 60.00, Setup once per
    order, and the stored lines hold the work center, minutes and flag and no rate (5). A kit with no operations
    reads an empty operations list beside its lines, and the cycle guard still runs (6). Press at 120.00 reads Cut
    60.00 and Setup 120.00, Weld still 30.00, and writes no revision (7). Press archived: a new bill naming it, or
    taking it from Cut, is refused; the old revision still reads Cut and Setup on Press with their minutes (8).
    Nothing posted and no stock moved on the way (10), and a backup restores the three tables as they are."""
    before = shop.moves()
    shop.masters()
    centers = shop.ids(t.work_center)
    operations = [{"operation": "Cut"}, {"operation": "Weld", "work_center": "Assembly", "minutes": "20"},
                  {"operation": "Setup", "work_center": "Press", "minutes": "60", "fixed_time": True}]
    card = shop.card("mfg_bom_save", finished_item="Finished", warehouse=MAIN, lines=PARTS, operations=operations)
    assert shop.rows(card, "Operation") == ["1. Cut on Press: 30 minutes for one unit",
                                            "2. Weld on Assembly: 20 minutes for one unit",
                                            "3. Setup on Press: 60 minutes once per order"]
    saved = shop.approve(card)
    assert saved["data"]["rev_no"] == 1 and saved["data"]["operations"] == [
        {"sequence": 1, "operation": "Cut", "work_center": "Press", "minutes": "30", "fixed_time": False},
        {"sequence": 2, "operation": "Weld", "work_center": "Assembly", "minutes": "20", "fixed_time": False},
        {"sequence": 3, "operation": "Setup", "work_center": "Press", "minutes": "60", "fixed_time": True}]
    first = saved["data"]["revision_id"]

    read = shop.read("get_bom", item="Finished")
    assert read["data"]["lines"] == PARTS
    assert read["data"]["operations"] == [
        {"sequence": 1, "operation": "Cut", "work_center": "Press", "minutes": "30", "fixed_time": False,
         "cost": "30.00"},
        {"sequence": 2, "operation": "Weld", "work_center": "Assembly", "minutes": "20", "fixed_time": False,
         "cost": "30.00"},
        {"sequence": 3, "operation": "Setup", "work_center": "Press", "minutes": "60", "fixed_time": True,
         "cost": "60.00"}]
    assert read["text"].splitlines() == [
        "Finished: revision 1 of 1, the latest, made in Main Warehouse, for one unit.",
        "Part-A: 2", "Part-B: 1",
        "Operations (3), at today's rates:",
        "1. Cut on Press: 30 minutes, 30.00 USD a unit",
        "2. Weld on Assembly: 20 minutes, 30.00 USD a unit",
        "3. Setup on Press: 60 minutes, 60.00 USD once per order"]
    assert [(a["what"], a["of"], a["value"]) for a in read["amounts"]] == [
        ("cost", "Cut", "30.00"), ("cost", "Weld", "30.00"), ("cost", "Setup", "60.00")]
    assert shop.stored(first) == [(1, "Cut", centers["Press"], "30", False),
                                  (2, "Weld", centers["Assembly"], "20", False),
                                  (3, "Setup", centers["Press"], "60", True)]
    assert not [c.name for c in t.bom_operation_line.columns if "rate" in c.name or "cost" in c.name]
    [listed] = shop.read("list_boms")["data"]["boms"]
    assert (listed["item"], listed["lines"], listed["operations"]) == ("Finished", 2, read["data"]["operations"])

    kit = shop.play("mfg_bom_save", finished_item="Part-A", warehouse=MAIN, lines=[{"component": "Part-B",
                                                                                   "qty": "1"}])
    assert "operations" not in kit["data"]
    kit_read = shop.read("get_bom", item="Part-A")
    assert (kit_read["data"]["lines"], kit_read["data"]["operations"]) == ([{"component": "Part-B", "qty": "1"}], [])
    assert kit_read["text"].splitlines() == [
        "Part-A: revision 1 of 1, the latest, made in Main Warehouse, for one unit.", "Part-B: 1"]
    assert shop.stored(kit["data"]["revision_id"]) == []
    loop = shop.act("mfg_bom_save", finished_item="Part-B", warehouse=MAIN, lines=[{"component": "Finished",
                                                                                   "qty": "1"}],
                    operations=[{"operation": "Cut"}])
    assert loop["code"] == "mfg_bom_cycle"

    revisions, lines = shop.count(t.revision), shop.count(t.bom_operation_line)
    card = shop.card("change_work_center", work_center="Press", hour_rate="120.00")
    assert shop.rows(card, "Hour rate") == ["60.00 to 120.00 USD an hour of machine and overhead cost"]
    assert shop.approve(card)["data"]["hour_rate"] == "120.00"
    assert costs(shop.read("get_bom", item="Finished")) == [("Cut", "60.00", False), ("Weld", "30.00", False),
                                                            ("Setup", "120.00", True)]
    assert (shop.count(t.revision), shop.count(t.bom_operation_line)) == (revisions, lines)

    archived = shop.play("archive_work_center", work_center="Press")
    assert archived["data"] == {"name": "Press", "active": False}
    assert [(w["name"], w["active"]) for w in shop.read("list_work_centers")["data"]["work_centers"]] == [
        ("Assembly", True), ("Press", False)]
    words = "Press is archived and cannot be used on a new bill of materials."
    shop.refused("mfg_bom_save", "mfg_work_center_archived", words, finished_item="Finished", warehouse=MAIN,
                 lines=PARTS, operations=[{"operation": "Bend", "work_center": "Press", "minutes": "5"}])
    shop.refused("mfg_bom_save", "mfg_work_center_archived", words, finished_item="Finished", warehouse=MAIN,
                 lines=PARTS, operations=[{"operation": "Cut"}])
    shop.refused("archive_work_center", "mfg_work_center_archived", words, work_center="Press")
    newer = shop.play("mfg_bom_save", finished_item="Finished", warehouse=MAIN, lines=PARTS,
                      operations=[{"operation": "Weld"}])
    assert newer["data"]["rev_no"] == 2
    old = shop.read("get_bom", revision=first)
    assert (old["data"]["revision"], old["data"]["latest"]) == (1, False)
    assert [(x["operation"], x["work_center"], x["minutes"]) for x in old["data"]["operations"]] == [
        ("Cut", "Press", "30"), ("Weld", "Assembly", "20"), ("Setup", "Press", "60")]
    assert costs(shop.read("get_bom", item="Finished")) == [("Weld", "30.00", False)]

    assert shop.moves() == before

    held = {table.name: shop.count(table) for table in (t.work_center, t.operation_master, t.bom_operation_line)}
    assert held == {"mfg_work_center": 2, "mfg_operation": 2, "mfg_bom_operation_line": 4}
    manifest = bk.backup(shop.engine, tmp_path / "backup")
    assert {name: manifest["tables"][name]["rows"] for name in held} == held
    name = f"mfg_centers_{secrets.token_hex(4)}_test"
    admin = create_engine(PG_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        bk.restore(tmp_path / "backup", bk.NewPostgresDatabase(PG_URL, name))
        restored = make_engine(make_url(PG_URL).set(database=name).render_as_string(hide_password=False))
        try:
            for table in (t.work_center, t.operation_master, t.bom_operation_line):
                with shop.engine.connect() as conn, restored.connect() as other:
                    assert sorted(other.execute(select(table)).all()) == sorted(conn.execute(select(table)).all())
        finally:
            restored.dispose()
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.dispose()


def test_minutes_are_exact_the_flag_is_stored_and_each_cost_is_rounded_once(shop):
    """Tests 9 and 11. Trim on Assembly for 7.5 minutes (not fixed) reads 11.25, Heat on Press for 0.5 minutes
    fixed-time reads 0.50, and their flags read back false and true (9); an operation on Bench, at 10.00 an hour,
    for 7 minutes reads 1.17, rounded once, half-up (11). A bill's operation with no work center, on an unknown one,
    or with no minutes or minutes not above zero is refused, and nothing is stored."""
    shop.play("add_work_center", name="Press", hour_rate="60.00", expense_account="6400")
    shop.play("add_work_center", name="Assembly", hour_rate="90.00", expense_account="6410")
    shop.play("add_work_center", name="Bench", hour_rate="10.00", expense_account="6410")
    shop.play("add_operation", name="Trim", work_center="Assembly", minutes="7.5")
    shop.play("add_operation", name="Heat", work_center="Press", minutes="0.5")
    shop.play("add_operation", name="Drill", work_center="Bench", minutes="7")

    for operation, code, words in (
            ({"operation": "Polish"}, "mfg_no_work_center", "An operation needs a work center."),
            ({"operation": "Polish", "work_center": "Lathe", "minutes": "5"}, "mfg_unknown_work_center",
             "No work center named Lathe."),
            ({"operation": "Polish", "work_center": "Bench"}, "mfg_bad_minutes",
             "Minutes must be a number greater than zero."),
            ({"operation": "Trim", "minutes": "0"}, "mfg_bad_minutes", "Minutes must be a number greater than zero.")):
        shop.refused("mfg_bom_save", code, words, finished_item="Finished", warehouse=MAIN, lines=PARTS,
                     operations=[operation])
    assert shop.count(t.revision) == 0

    saved = shop.play("mfg_bom_save", finished_item="Finished", warehouse=MAIN, lines=PARTS,
                      operations=[{"operation": "Trim", "sequence": 10},
                                  {"operation": "Heat", "sequence": 20, "fixed_time": True},
                                  {"operation": "Drill", "sequence": 30}])
    read = shop.read("get_bom", item="Finished")
    assert costs(read) == [("Trim", "11.25", False), ("Heat", "0.50", True), ("Drill", "1.17", False)]
    assert [(x["sequence"], x["minutes"]) for x in read["data"]["operations"]] == [(10, "7.5"), (20, "0.5"),
                                                                                    (30, "7")]
    centers = shop.ids(t.work_center)
    assert shop.stored(saved["data"]["revision_id"]) == [(10, "Trim", centers["Assembly"], "7.5", False),
                                                         (20, "Heat", centers["Press"], "0.5", True),
                                                         (30, "Drill", centers["Bench"], "7", False)]
