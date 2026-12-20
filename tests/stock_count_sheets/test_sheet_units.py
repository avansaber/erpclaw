"""Count sheets against a plan, with mocked reads, no database."""
import copy
import datetime as dt
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from erpclaw_core import approvals, ledger, masters
from erpclaw_core.common import Refusal
from erpclaw_core.contracts import check_card_amounts
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import service as s
from erpclaw_stock import count_sheets as o
from erpclaw_stock.valuation import Group

D = Decimal
TODAY = dt.date(2026, 11, 15)
PLAN_DATE = dt.date(2026, 11, 15)


def line(item=None, quantity="38", **extra):
    out = dict(quantity=quantity)
    if item is not None:
        out["item"] = item
    out.update(extra)
    return out


def sheet(*rows, **extra):
    return o.RecordCountSheet.model_validate(dict(plan="CP-2026-00001", lines=list(rows), **extra))


class ReadRows:
    def __init__(self, first=None, scalar=None):
        self.first_value, self.scalar = first, scalar

    def first(self):
        return self.first_value

    def scalar_one(self):
        return self.scalar

    def scalar_one_or_none(self):
        return self.scalar

    def scalars(self):
        return iter(self.scalar or [])

    def mappings(self):
        inner = self

        class Maps:
            def one_or_none(self):
                return inner.first_value

            def one(self):
                return inner.first_value

            def all(self):
                return inner.scalar or []

            def first(self):
                return inner.first_value

        return Maps()


class Boundaries:
    def __init__(self):
        self.events, self.inserts = [], []
        self.status, self.contract, self.outcome = "consumed", o.NAME, None

    def execute(self, stmt):
        from sqlalchemy.sql.dml import Insert

        if isinstance(stmt, Insert):
            self.events.append("insert:" + stmt.table.name)
            self.inserts.append((stmt.table.name, stmt.compile().params))
            return ReadRows()
        sql = str(stmt)
        if "approval.contract" in sql:
            return ReadRows(SimpleNamespace(status=self.status, contract=self.contract))
        if "operation_outcome.key" in sql:
            return ReadRows(self.outcome)
        if "FROM stock_bin" in sql:  # the books hold no bins
            return ReadRows()
        if "account_map.id" in sql:
            return ReadRows(scalar=[])
        raise AssertionError("Unexpected SQL boundary: " + sql)


@pytest.fixture
def world(monkeypatch):
    conn = Boundaries()
    ctx = SimpleNamespace(conn=conn, company_id="co", company_name="Test Books",
                          currency="USD", today=TODAY, extra={"commit": "approval"})
    items = {
        "board": dict(id="board", name="Circuit Board", unit="each", kind="stock"),
        "wire": dict(id="wire", name="Copper Wire", unit="each", kind="stock"),
        "housing": dict(id="housing", name="Motor Housing Unit", unit="each", kind="stock"),
        "widget": dict(id="widget", name="Widget", unit="each", kind="stock"),
        "nail": dict(id="nail", name="Nail", unit="each", kind="stock"),
    }
    wh = dict(id="wh", name="Main Warehouse", account_id="inv", is_default=True)
    stocks = {key: dict(id="stock-" + key, item_id=key, method="fifo",
                        default_warehouse_id="wh") for key in items}
    states = {
        "board": dict(qty=D(40), value=D("1200.00"), head="head-board",
                      groups=[Group("g-board", D(40), D("1200.00"))]),
        "wire": dict(qty=D(60), value=D("1080.00"), head="head-wire",
                     groups=[Group("g-wire", D(60), D("1080.00"))]),
        "housing": dict(qty=D(12), value=D("792.00"), head="head-housing",
                        groups=[Group("g-housing", D(12), D("792.00"))]),
        "widget": dict(qty=D(50), value=D("600.00"), head="head-widget",
                       groups=[Group("g-widget", D(50), D("600.00"))]),
        "nail": dict(qty=D(10000), value=D("300.00"), head="head-nail",
                     groups=[Group("g-nail", D(10000), D("300.00"))]),
    }
    by_name = {v["name"]: v for v in items.values()}
    plan_row = dict(id="plan-1", number="CP-2026-00001", warehouse_id="wh",
                    plan_date=PLAN_DATE)
    planned = [
        dict(id="pl-1", plan_id="plan-1", line_no=1, item_id="board", lot_id=None,
             expected_qty=D(40), expected_value=D("1200.00"), head_seq=3, label="Circuit Board"),
        dict(id="pl-2", plan_id="plan-1", line_no=2, item_id="wire", lot_id=None,
             expected_qty=D(60), expected_value=D("1080.00"), head_seq=3, label="Copper Wire"),
        dict(id="pl-3", plan_id="plan-1", line_no=3, item_id="housing", lot_id=None,
             expected_qty=D(12), expected_value=D("792.00"), head_seq=3, label="Motor Housing Unit"),
    ]

    def find_item(ctx, said):
        if said in by_name:
            return dict(by_name[said])
        lowered = said.strip().casefold()
        for name, row in by_name.items():
            if name.casefold() == lowered:
                return dict(row)
        raise Refusal(f"I can't find a item called '{said}'.", "item_unknown")

    monkeypatch.setattr(masters, "find_item", find_item)
    monkeypatch.setattr(masters, "_norm", lambda v: v.strip().casefold())
    monkeypatch.setattr(s, "stock_item", lambda ctx, iid: dict(stocks[iid]))
    monkeypatch.setattr(s, "warehouses", lambda ctx: [dict(wh)])
    monkeypatch.setattr(s, "warehouse", lambda ctx, wid: dict(wh))
    monkeypatch.setattr(s, "on_hand",
                        lambda ctx, iid, wid: (states[iid]["qty"], states[iid]["value"]))

    def pair(ctx, pairs, iid, wid, when, *, lock, dated=True):
        st = states.get(iid, dict(qty=D(0), value=D(0), head=None, groups=[]))
        head = dict(id=st["head"], qty=st["qty"], value=st["value"],
                    last_date=dt.date(2026, 1, 1), last_seq=3) if st["head"] else None
        key = (iid, wid)
        if key not in pairs:
            pairs[key] = s.Pair(dict(stocks[iid]), dict(wh), "inv", head,
                                st["qty"], st["value"], copy.deepcopy(st["groups"]))
        return pairs[key]

    monkeypatch.setattr(s, "_pair", pair)
    monkeypatch.setattr(s, "_inventory_account_row",
                        lambda ctx, aid, name: dict(id="inv", number="1300", name="Inventory"))
    monkeypatch.setattr(ledger, "open_period",
                        lambda ctx, when: dict(id="period", fiscal_year_id="fy", status="open"))
    monkeypatch.setattr(ledger, "account_by_type",
                        lambda ctx, name: dict(id="adjust", number="5200",
                                               name="Stock Adjustment"))
    monkeypatch.setattr(ledger, "check_post",
                        lambda ctx, when, kind, vid, lines: lines)
    monkeypatch.setattr(o.integration, "system_of_record", lambda ctx, area: ("native", None))
    monkeypatch.setattr(REGISTRY, "contract_plugin", {o.NAME: "stock"})
    monkeypatch.setattr(approvals, "row_digest", lambda *args: "digest")
    monkeypatch.setattr(o, "_read_plan", lambda ctx, number: (dict(plan_row),
                                                              [dict(r) for r in planned],
                                                              dict(wh), None))
    monkeypatch.setattr(o, "_find_plan_tables", lambda: (None, None))
    return SimpleNamespace(ctx=ctx, conn=conn, items=items, wh=wh, stocks=stocks,
                           states=states, plan_row=plan_row, planned=planned)


def test_year_end_loss_match_gain(world):
    inp = sheet(line("Circuit Board", "38"), line("Copper Wire", "60"),
                line("Motor Housing Unit", "13"))
    plan = o.plan_sheet(world.ctx, inp)
    assert [(r.item["name"], r.books_qty, r.counted, r.difference) for r in plan.observations] == [
        ("Circuit Board", D(40), D(38), D(-2)),
        ("Copper Wire", D(60), D(60), D(0)),
        ("Motor Housing Unit", D(12), D(13), D(1)),
    ]
    assert [(m.direction, m.value) for m in plan.moves] == [("out", D("60.00")),
                                                            ("in", D("66.00"))]
    assert plan.gross == D("126.00") and plan.net == D("6.00")
    assert [(l.account_id, l.debit, l.credit) for l in plan.lines] == [
        ("inv", D("66.00"), D(0)), ("adjust", D(0), D("66.00")),
        ("adjust", D("60.00"), D(0)), ("inv", D(0), D("60.00"))]
    assert plan.warnings == [] and plan.not_counted == 0
    card = o.preview_sheet(world.ctx, inp).card
    rows = dict(card.lines)
    assert rows["Plan"] == "CP-2026-00001, Main Warehouse"
    assert "books 40, counted 38, difference -2 each" in rows["Circuit Board"]
    assert "books 60, counted 60, difference 0 each" in rows["Copper Wire"]
    assert "books 12, counted 13, difference 1 each" in rows["Motor Housing Unit"]
    assert "60.00 USD at FIFO cost" in rows["Difference Circuit Board"]
    assert "66.00 USD at average cost on hand" in rows["Difference Motor Housing Unit"]
    assert rows["Total adjustment"] == "6.00 USD"
    assert len(card.books) == 4
    check_card_amounts(card.as_dict())


def test_partial_entry_warns_and_closes(world, monkeypatch):
    world.planned.append(dict(id="pl-4", plan_id="plan-1", line_no=4, item_id="widget",
                              lot_id=None, expected_qty=D(50),
                              expected_value=D("600.00"), head_seq=3, label="Widget"))
    monkeypatch.setattr(o, "_resolve_item",
                        lambda ctx, ln, idx: (dict(world.items["widget"]), None))
    inp = sheet(line(quantity="48", scan="5901234123457"))
    plan = o.plan_sheet(world.ctx, inp)
    assert len(plan.observations) == 1
    row = plan.observations[0]
    assert (row.books_qty, row.counted, row.difference) == (D(50), D(48), D(-2))
    assert plan.moves[0].value == D("24.00") and plan.net == D("-24.00")
    not_counted = "3 lines not counted: Circuit Board, Copper Wire and Motor Housing Unit."
    assert plan.warnings == [not_counted]
    card = o.preview_sheet(world.ctx, inp).card
    assert card.warnings == [not_counted]
    assert dict(card.lines)["Total adjustment"] == "-24.00 USD"
    check_card_amounts(card.as_dict())


def test_second_entry_is_refused(world, monkeypatch):
    monkeypatch.setattr(o, "_read_plan", lambda ctx, number: (dict(world.plan_row),
                                                              [dict(r) for r in world.planned],
                                                              dict(world.wh), "SC-2026-00001"))
    with pytest.raises(Refusal) as exc:
        o.plan_sheet(world.ctx, sheet(line("Copper Wire", "60")))
    assert exc.value.code == "count_already_entered"
    assert exc.value.message == "CP-2026-00001 was entered on SC-2026-00001; plan a new count."


def test_no_difference_posts_nothing(world):
    inp = sheet(line("Circuit Board", "40"), line("Copper Wire", "60"),
                line("Motor Housing Unit", "12"))
    plan = o.plan_sheet(world.ctx, inp)
    assert plan.moves == [] and plan.lines == []
    assert plan.gross == D(0) and plan.net == D(0)
    card = o.preview_sheet(world.ctx, inp).card
    assert dict(card.lines)["Accounting destination"] == "No ledger posting"
    assert card.books == ["Nothing posts to the books: the count matches the books."]
    assert "Total adjustment" not in dict(card.lines)
    check_card_amounts(card.as_dict())


def test_gain_where_books_hold_none_needs_rate(world):
    world.states["widget"] = dict(qty=D(0), value=D(0), head=None, groups=[])
    with pytest.raises(Refusal) as exc:
        o.plan_sheet(world.ctx, sheet(line("Widget", "5")))
    assert exc.value.code == "rate_missing"
    assert exc.value.data["field"] == "lines.0.rate"
    plan = o.plan_sheet(world.ctx, sheet(line("Widget", "5", rate="12.00")))
    assert plan.moves[0].value == D("60.00")


def test_line_not_on_plan_counts_the_same(world):
    inp = sheet(line("Circuit Board", "40"), line("Copper Wire", "60"),
                line("Motor Housing Unit", "12"), line("Widget", "48"))
    plan = o.plan_sheet(world.ctx, inp)
    assert len(plan.moves) == 1 and plan.moves[0].value == D("24.00")
    assert plan.not_counted == 0


def test_moved_since_plan_warns(world):
    world.states["widget"] = dict(qty=D(48), value=D("576.00"), head="head-widget",
                                  groups=[Group("g-widget", D(48), D("576.00"))])
    world.planned.append(dict(id="pl-4", plan_id="plan-1", line_no=4, item_id="widget",
                              lot_id=None, expected_qty=D(50),
                              expected_value=D("600.00"), head_seq=1, label="Widget"))
    inp = sheet(line("Widget", "48"))
    plan = o.plan_sheet(world.ctx, inp)
    assert "Widget moved since the plan: planned 50, books now 48." in plan.warnings


def test_duplicate_item_and_lot(world):
    with pytest.raises(Refusal) as exc:
        o.plan_sheet(world.ctx, sheet(line("Copper Wire", "60"), line("Copper Wire", "59")))
    assert exc.value.code == "count_duplicate"


def test_date_before_plan_is_refused(world):
    with pytest.raises(Refusal) as exc:
        o.plan_sheet(world.ctx, sheet(line("Copper Wire", "60"), date=dt.date(2026, 11, 14)))
    assert exc.value.code == "count_date_before_plan"


def test_unknown_plan(world, monkeypatch):
    def missing(ctx, number):
        raise Refusal(f"I can't find a count plan numbered {number}.", "count_plan_unknown")

    monkeypatch.setattr(o, "_read_plan", missing)
    with pytest.raises(Refusal) as exc:
        o.plan_sheet(world.ctx, sheet(line("Copper Wire", "60")))
    assert exc.value.code == "count_plan_unknown"


def test_line_needs_item_or_scan():
    with pytest.raises(ValidationError):
        o.RecordCountSheet.model_validate(dict(plan="CP-2026-00001",
                                               lines=[dict(quantity="5")]))


def test_negative_count_is_refused():
    with pytest.raises(Refusal) as exc:
        o.RecordCountSheet.model_validate(dict(plan="CP-2026-00001",
                                               lines=[dict(item="Widget", quantity="-1")]))
    assert exc.value.code == "count_negative"


def test_zero_count_is_allowed(world):
    plan = o.plan_sheet(world.ctx, sheet(line("Copper Wire", "0")))
    assert plan.observations[0].difference == D(-60)
    assert plan.moves[0].value == D("1080.00")


def test_more_than_sixty_folds_matches(world, monkeypatch):
    for n in range(65):
        name = f"Part {n:03d}"
        key = f"part-{n}"
        world.items[key] = dict(id=key, name=name, unit="each", kind="stock")
        world.stocks[key] = dict(id="stock-" + key, item_id=key, method="fifo",
                                 default_warehouse_id="wh")
        world.states[key] = dict(qty=D(10), value=D("100.00"), head=f"head-{key}",
                                 groups=[Group(f"g-{key}", D(10), D("100.00"))])
        world.planned.append(dict(id=f"pl-{key}", plan_id="plan-1", line_no=10 + n,
                                  item_id=key, lot_id=None, expected_qty=D(10),
                                  expected_value=D("100.00"), head_seq=3, label=name))

    def find_item(ctx, said):
        for row in world.items.values():
            if row["name"] == said:
                return dict(row)
        raise Refusal(f"I can't find a item called '{said}'.", "item_unknown")

    monkeypatch.setattr(masters, "find_item", find_item)
    rows = [line(f"Part {n:03d}", "10") for n in range(64)]
    rows.append(line("Part 064", "9"))
    card = o.preview_sheet(world.ctx, sheet(*rows)).card
    labels = [label for label, _ in card.lines]
    assert "Part 064" in labels
    assert "Part 000" not in labels
    assert dict(card.lines)["Matches"] == "64 lines match the books"
    assert len(card.lines) <= 100
    check_card_amounts(card.as_dict())


def test_scan_unknown(world):
    with pytest.raises(Refusal) as exc:
        o.plan_sheet(world.ctx, sheet(line(quantity="48", scan="000")))
    assert exc.value.code == "scan_unknown"


def test_commit_writes_voucher_lines_and_posts(world, monkeypatch):
    inp = sheet(line("Circuit Board", "38"), line("Copper Wire", "60"),
                line("Motor Housing Unit", "13"))
    world.conn.events.clear()
    monkeypatch.setattr(o, "next_stock_count_number", lambda ctx, when: "SC-2026-00001")
    seen = []

    def entry(ctx, mv, when, kind, vid):
        assert kind == "stock_count"
        seen.append((mv.line_no, mv.direction, mv.qty, mv.value))
        world.conn.events.append("entry")
        return f"entry-{mv.line_no}"

    monkeypatch.setattr(s, "_entry_id", entry)
    monkeypatch.setattr(s, "authorize", lambda ctx, trusted, name: None)
    monkeypatch.setattr(s, "check_fresh", lambda ctx, pairs, rows=None, trusted=None: None)
    monkeypatch.setattr(ledger, "post",
                        lambda ctx, when, kind, vid, lines, **kw: world.conn.events.append("post"))
    result = o.commit_sheet(world.ctx, inp, "key")
    assert result.data["plan"] == "CP-2026-00001"
    assert result.data["number"] == "SC-2026-00001"
    assert result.data["adjustments"] == 2
    assert seen == [(1, "out", D(2), D("60.00")), (3, "in", D(1), D("66.00"))]


def test_commit_without_difference_writes_voucher_only(world, monkeypatch):
    inp = sheet(line("Copper Wire", "60"))
    world.planned[:] = [r for r in world.planned if r["item_id"] == "wire"]
    monkeypatch.setattr(o, "next_stock_count_number", lambda ctx, when: "SC-2026-00002")
    monkeypatch.setattr(s, "authorize", lambda ctx, trusted, name: None)
    monkeypatch.setattr(s, "check_fresh", lambda ctx, pairs, rows=None, trusted=None: None)

    def fail_post(*args, **kwargs):
        raise AssertionError("no posting for a matching sheet")

    monkeypatch.setattr(ledger, "post", fail_post)
    result = o.commit_sheet(world.ctx, inp, "key")
    assert result.data["adjustments"] == 0
    assert world.conn.inserts and world.conn.inserts[0][0] == "stock_voucher"
    assert all(name == "stock_voucher" for name, _ in world.conn.inserts)
