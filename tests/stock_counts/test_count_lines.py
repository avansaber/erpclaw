"""Count lines with lots, units and scans, against in-memory books.

A fake world stands in for the database (as the stock count units do), with
stand-in lot, barcode and unit stores scripted per test. A scanned count posts
exactly as the same count typed; a line in another unit converts through the
unit store; each line of a lot-tracked item counts one lot or the untracked
rest; a difference on a serial-tracked item is refused.
"""
import copy
import datetime as dt
import json
from decimal import Decimal, ROUND_HALF_UP
from types import SimpleNamespace

import pytest
from approval_recording import RecordedApproval
from sqlalchemy.sql.dml import Insert

from erpclaw_core import approvals, ledger, masters
from erpclaw_core.common import Refusal
from erpclaw_core.contracts import check_card_amounts
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import count_stock as o, service as s
from erpclaw_stock.valuation import Group

D = Decimal
TODAY = dt.date(2026, 11, 4)


class FakeLots:
    """A stand-in lot store: scripted rows and hands per item and warehouse."""

    def __init__(self):
        self.rows = {}
        self.hands = {}

    def add(self, item_id, number, qty, expiry=None, wh="wh"):
        row = {"id": f"lot-{item_id}-{number}", "company_id": "co", "item_id": item_id,
               "number": number, "expiry_date": expiry}
        self.rows[(item_id, number.strip().casefold())] = row
        self.hands.setdefault((item_id, wh), []).append(
            SimpleNamespace(lot_id=row["id"], number=number, expiry=expiry, qty=D(qty)))
        return row

    def lookup(self, ctx, item_id, number):
        row = self.rows.get((item_id, number.strip().casefold()))
        return None if row is None else dict(row)

    def on_hand(self, ctx, item_id, warehouse_id, valued=True):
        return [SimpleNamespace(lot_id=h.lot_id, number=h.number, expiry=h.expiry, qty=h.qty)
                for h in self.hands.get((item_id, warehouse_id), [])]


class FakeBarcodes:
    """A stand-in barcode store: exact text matches, with mismatch checks."""

    def __init__(self, items):
        self.items = items
        self.codes = {}

    def stick(self, code, item_id, unit=None):
        self.codes[code] = (item_id, unit)

    def resolve_barcode(self, ctx, text):
        code = text.strip()
        if code not in self.codes:
            raise Refusal(f"No barcode {code} is in these books.", "scan_unknown")
        item_id, scan_unit = self.codes[code]
        found = next(v for v in self.items.values() if v["id"] == item_id)
        return {"item": found, "unit": scan_unit, "code": code, "kind": "plain"}

    def scan_line(self, ctx, scan, item, unit, field):
        code = scan.strip()
        if code not in self.codes:
            raise Refusal(f"No barcode {code} is in these books.", "scan_unknown")
        item_id, scan_unit = self.codes[code]
        found = next(v for v in self.items.values() if v["id"] == item_id)
        if item is not None:
            if item["id"] != found["id"]:
                raise Refusal(f"Scan {code} is {found['name']}, not {item['name']}.",
                              "scan_mismatch", field=field)
            found = item
        if unit is not None:
            want = unit.strip()
            if scan_unit is None:
                if want != found["unit"]:
                    raise Refusal(f"Scan {code} holds no unit, so {want} does not match it.",
                                  "scan_mismatch", field=field)
            elif want != scan_unit:
                raise Refusal(f"Scan {code} is in {scan_unit}, not {want}.", "scan_mismatch", field=field)
            scan_unit = want if scan_unit is None else scan_unit
        return {"item": found, "unit": scan_unit, "code": code, "kind": "plain"}


class FakeUnits:
    """A stand-in unit store: carton holds 1000 each; gram is another category."""

    def __init__(self):
        self.units = {"each": ("count", D(1)), "carton": ("count", D(1000)),
                      "speck": ("count", D("0.00001")), "gram": ("mass", D(1))}

    def stock_quantity(self, ctx, item, quantity, unit):
        want = unit.strip()
        match = next((n for n in self.units if n.casefold() == want.casefold()), None)
        if match is None:
            raise Refusal(f"I can't find a unit called '{want}'.", "unit_unknown", field="unit")
        stock = item["unit"]
        if self.units[match][0] != self.units[stock][0]:
            raise Refusal(f"{match} is a {self.units[match][0]} unit. {stock} is the stock unit: "
                          "both must share a category.", "unit_wrong_category", field="unit")
        exact = D(quantity) * self.units[match][1] / self.units[stock][1]
        rounded = exact.quantize(D("0.0001"), rounding=ROUND_HALF_UP)
        if rounded == 0:
            raise Refusal(f"{format(D(quantity), 'f')} {match} is 0 {stock} at 4 places, "
                          "so nothing would move.", "uom_rounds_to_zero")
        factor = (self.units[match][1] / self.units[stock][1]).quantize(D("0.000001"),
                                                                        rounding=ROUND_HALF_UP)
        return SimpleNamespace(stock_quantity=rounded, stock_unit=stock, factor=factor)


def row(item="Widget", counted="48", warehouse="Main Warehouse", **extra):
    args = dict(counted=counted, warehouse=warehouse, **extra)
    if item is not None:
        args["item"] = item
    return args


def inputs(*rows, **extra):
    return o.RecordStockCount.model_validate(dict(lines=list(rows) or [row()], **extra))


def plain_issue(real):
    """The service's issue with the lot and serial keys set aside: the fake
    world scripts lots itself, so the real issue prices the bare line and the
    count carries the lot onto the move."""
    def go(ctx, lines, posting_date, *, lock, first_line=1, sale=False):
        bare = [{key: value for key, value in line.items() if key not in ("lot", "serial")}
                for line in lines]
        return real(ctx, bare, posting_date, lock=lock, first_line=first_line)
    return go


class ReadRows:
    def __init__(self, first=None, scalar=None): self.first_value, self.scalar = first, scalar
    def first(self): return self.first_value
    def scalar_one(self): return self.scalar
    def scalar_one_or_none(self): return self.scalar
    def scalars(self): return iter(self.scalar or [])


class Boundaries:
    def __init__(self):
        self.events, self.inserts, self.read_set, self.mapping_queries = [], [], [], []
        self.status, self.contract, self.outcome = "consumed", o.NAME, None
    def execute(self, stmt):
        if isinstance(stmt, Insert):
            self.events.append("insert:" + stmt.table.name)
            self.inserts.append((stmt.table.name, stmt.compile().params))
            return ReadRows()
        sql = str(stmt)
        if "approval.contract" in sql: return ReadRows(SimpleNamespace(status=self.status, contract=self.contract))
        if "operation_outcome.key" in sql: return ReadRows(self.outcome)
        if "approval.read_set_json" in sql:
            return ReadRows(scalar=json.dumps([[table, key, "digest"] for table, key in self.read_set]))
        if "FROM stock_bin" in sql: return ReadRows()  # the books hold no bins
        if "account_map.id" in sql:
            self.mapping_queries.append(stmt)
            return ReadRows(scalar=["map-inv", "map-adjust"])
        raise AssertionError("Unexpected SQL boundary: " + sql)


@pytest.fixture
def world(monkeypatch):
    conn = Boundaries()
    ctx = SimpleNamespace(conn=conn, company_id="co", company_name="Test Books", currency="USD", today=TODAY,
                          extra={"commit": "approval"})
    items = {"widget": dict(id="widget", name="Widget", unit="each", kind="stock", standard_rate=D("12")),
             "nail": dict(id="nail", name="Nail", unit="each", kind="stock", standard_rate=D("1")),
             "jar": dict(id="jar", name="Glass Jar", unit="each", kind="stock", standard_rate=D("5"),
                         lot_tracked=True, lot_required_on="none"),
             "pump": dict(id="pump", name="Pump", unit="each", kind="stock", standard_rate=D("180"),
                          serial_tracked=True)}
    whs = [dict(id="wh", name="Main Warehouse", account_id="inv", is_default=True),
           dict(id="shop", name="Shop Warehouse", account_id="inv", is_default=False)]
    stocks = {key: dict(id="stock-" + key, item_id=key, method="moving_average",
                        default_warehouse_id="wh") for key in items}
    states = {
        ("widget", "wh"): dict(qty=D(50), value=D("600.00"), head="head-widget",
                               last_date=dt.date(2026, 1, 1), groups=[]),
        ("nail", "wh"): dict(qty=D(10000), value=D("300.00"), head="head-nail",
                             last_date=dt.date(2026, 1, 1), groups=[]),
        ("jar", "wh"): dict(qty=D(50), value=D("250.00"), head="head-jar",
                            last_date=dt.date(2026, 1, 1), groups=[]),
        ("pump", "wh"): dict(qty=D(3), value=D("540.00"), head="head-pump",
                             last_date=dt.date(2026, 1, 1), groups=[])}
    def state(iid, wid):
        return states.get((iid, wid), dict(qty=D(0), value=D(0), head=None,
                                           last_date=dt.date(2026, 1, 1), groups=[]))
    inventory = dict(id="inv", number="1300", name="Inventory", frozen=False)
    adjustment = dict(id="adjust", number="5200", name="Stock Adjustment", frozen=False)
    period = dict(id="period", fiscal_year_id="fy", status="open")
    monkeypatch.setattr(masters, "find_item",
                        lambda ctx, said: masters._match(list(items.values()), said, "item", plural=True))
    monkeypatch.setattr(s, "stock_item", lambda ctx, iid: dict(stocks[iid]))
    monkeypatch.setattr(s, "warehouses", lambda ctx: whs)
    monkeypatch.setattr(s, "warehouse", lambda ctx, wid: copy.deepcopy(next(x for x in whs if x["id"] == wid)))
    monkeypatch.setattr(s, "on_hand", lambda ctx, iid, wid: (state(iid, wid)["qty"], state(iid, wid)["value"]))
    monkeypatch.setattr(ledger, "open_period", lambda ctx, when: dict(period))
    def pair(ctx, pairs, iid, wid, when, *, lock, dated=True):
        st = state(iid, wid)
        head = dict(id=st["head"], qty=st["qty"], value=st["value"], last_date=st["last_date"],
                    last_seq=3) if st["head"] else None
        p = s.Pair(copy.deepcopy(stocks[iid]), copy.deepcopy(next(x for x in whs if x["id"] == wid)),
                   "inv", head, st["qty"], st["value"], copy.deepcopy(st["groups"]))
        if dated:
            s.check_date(ctx, when, head)
        return p
    monkeypatch.setattr(s, "_pair", pair)
    monkeypatch.setattr(s, "_inventory_account_row", lambda *a: dict(inventory))
    def role(ctx, name):
        assert name == "stock_adjustment"
        return dict(adjustment)
    monkeypatch.setattr(ledger, "account_by_type", role)
    def check(ctx, when, kind, vid, lines):
        assert kind == "stock_count" and lines
        conn.events.append("preflight")
        return lines
    monkeypatch.setattr(ledger, "check_post", check)
    monkeypatch.setattr(o.integration, "system_of_record", lambda ctx, area: ("native", None))
    def no_map(*args): raise AssertionError("No mapping expected")
    monkeypatch.setattr(o.integration, "account_codes", no_map)
    monkeypatch.setattr(REGISTRY, "contract_plugin", {o.NAME: "stock"})
    monkeypatch.setattr(approvals, "row_digest", lambda *args: "digest")
    authority = RecordedApproval(ctx, lambda: SimpleNamespace(status=conn.status, contract=conn.contract,
                                                              company_id="co"), lambda: conn.outcome)
    authority.wrap(monkeypatch, o, "commit_count")
    lots, codes, units = FakeLots(), FakeBarcodes(items), FakeUnits()
    monkeypatch.setattr(o, "find_lot", lots.lookup)
    monkeypatch.setattr(o, "lots_on_hand", lots.on_hand)
    monkeypatch.setattr(o, "resolve_barcode", codes.resolve_barcode)
    monkeypatch.setattr(o, "scan_line", codes.scan_line)
    monkeypatch.setattr(o, "stock_quantity", units.stock_quantity)
    monkeypatch.setattr(s, "_issue_moves", plain_issue(s._issue_moves))
    world = SimpleNamespace(ctx=ctx, authority=authority, conn=conn, items=items, whs=whs, stocks=stocks,
                            states=states, state=state, inventory=inventory, adjustment=adjustment,
                            period=period, lots=lots, codes=codes, units=units)
    codes.stick("5901234123457", "widget")
    return world


def prepare_commit(world, monkeypatch, inp):
    world.conn.read_set = o.count_read_set(world.ctx, inp)
    world.conn.events.clear()
    def number(ctx, series, when):
        assert series == "SC" and when == (inp.date or TODAY)
        world.conn.events.append("number")
        return "SC-2026-00001"
    monkeypatch.setattr(o, "next_number", number)
    movements = []
    def entry(ctx, mv, when, kind, vid):
        assert kind == "stock_count"
        movements.append(mv)
        world.conn.events.append("entry")
        return "entry-" + str(mv.line_no)
    monkeypatch.setattr(s, "_entry_id", entry)
    def post(ctx, when, kind, vid, lines, **kw):
        assert kind == "stock_count" and lines and kw == {"operation_key": "key"}
        world.conn.events.append("post")
    monkeypatch.setattr(ledger, "post", post)
    return movements


def test_scanned_count_posts_exactly_as_the_same_count_typed(world):
    typed = o.plan_count(world.ctx, inputs(row(counted=48)))
    scanned = o.plan_count(world.ctx, inputs(row(None, counted=48, scan="5901234123457")))
    assert (scanned.observations[0].books_qty, scanned.observations[0].counted,
            scanned.observations[0].difference) == (D(50), D(48), D(-2))
    assert [(mv.direction, mv.qty, mv.value) for mv in scanned.moves] == [("out", D(2), D("24.00"))]
    assert [(mv.direction, mv.qty, mv.value) for mv in typed.moves] == [("out", D(2), D("24.00"))]
    assert [(ln.account_id, ln.debit, ln.credit) for ln in scanned.lines] == [("adjust", D(24), D(0)),
                                                                              ("inv", D(0), D(24))]
    assert [(ln.account_id, ln.debit, ln.credit) for ln in typed.lines] == [("adjust", D(24), D(0)),
                                                                            ("inv", D(0), D(24))]
    assert (approvals._preview(world.ctx, o.CONTRACT, inputs(row(None, counted=48, scan="5901234123457")))["lines"]
            == approvals._preview(world.ctx, o.CONTRACT, inputs(row(counted=48)))["lines"])


def test_scan_unknown_and_mismatch(world):
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row(None, counted=48, scan="123")))
    assert exc.value.code == "scan_unknown" and exc.value.data["field"] == "lines.0.scan"
    assert exc.value.message == "No barcode 123 is in these books."
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row("Nail", counted=48, scan="5901234123457")))
    assert exc.value.code == "scan_mismatch" and exc.value.data["field"] == "lines.0.scan"
    assert world.conn.events == []


def test_line_without_item_and_scan_is_refused(world):
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row(None, counted=48)))
    assert exc.value.code == "item_or_scan_required" and exc.value.data["field"] == "lines.0.item"
    assert world.conn.events == []


def test_count_in_cartons_converts_and_keeps_the_unit(world, monkeypatch):
    plan = o.plan_count(world.ctx, inputs(row("Nail", counted="9.5", unit="carton")))
    obs = plan.observations[0]
    assert (obs.books_qty, obs.counted, obs.difference) == (D(10000), D(9500), D(-500))
    assert (obs.unit, obs.unit_qty) == ("carton", D("9.5"))
    assert plan.moves[0].qty == D(500) and plan.moves[0].value == D("15.00")
    card = approvals._preview(world.ctx, o.CONTRACT, inputs(row("Nail", counted="9.5", unit="carton")))
    assert dict(card["lines"])["Nail"] == ("Main Warehouse: books 10000, counted 9.5 carton (9500 each), "
                                           "difference -500 each, value 15.00 USD; moving-average cost")
    check_card_amounts(card)
    movements = prepare_commit(world, monkeypatch, inputs(row("Nail", counted="9.5", unit="carton")))
    o.commit_count(world.ctx, inputs(row("Nail", counted="9.5", unit="carton")), "key")
    assert (movements[0].unit, movements[0].unit_qty) == ("carton", D("9.5"))


def test_scan_barcode_unit_becomes_the_line_unit(world):
    world.codes.stick("CTN-1", "nail", unit="carton")
    plan = o.plan_count(world.ctx, inputs(row(None, counted="9.5", scan="CTN-1")))
    assert (plan.observations[0].counted, plan.observations[0].unit) == (D(9500), "carton")
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row(None, counted="9.5", scan="CTN-1", unit="each")))
    assert exc.value.code == "scan_mismatch"


def test_gain_at_zero_books_takes_the_rate_in_the_line_unit(world):
    plan = o.plan_count(world.ctx, inputs(row(counted="2", warehouse="Shop Warehouse", rate="30.00",
                                              unit="carton")))
    mv = plan.moves[0]
    assert (mv.qty, mv.value, mv.qty_after) == (D(2000), D("60.00"), D(2000))
    assert plan.observations[0].rate_used == D("30.00")
    card = approvals._preview(world.ctx, o.CONTRACT, inputs(row(counted="2", warehouse="Shop Warehouse",
                                                                rate="30.00", unit="carton")))
    assert "at owner cost 30.00 USD per carton" in dict(card["lines"])["Widget"]
    check_card_amounts(card)
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row(counted="2", warehouse="Shop Warehouse", unit="carton")))
    assert exc.value.code == "rate_missing" and exc.value.data["field"] == "lines.0.rate"
    assert "per carton" in exc.value.message and "2 found" in exc.value.message


def test_loss_and_gain_on_two_lots_of_one_item(world):
    world.lots.add("jar", "A-77", "30", expiry=dt.date(2027, 6, 30))
    world.lots.add("jar", "B-12", "20", expiry=dt.date(2027, 3, 31))
    inp = inputs(row("Glass Jar", counted=28, lot="A-77"), row("Glass Jar", counted=23, lot="B-12"))
    plan = o.plan_count(world.ctx, inp)
    first, second = plan.observations
    assert (first.books_qty, first.counted, first.difference) == (D(30), D(28), D(-2))
    assert (second.books_qty, second.counted, second.difference) == (D(20), D(23), D(3))
    assert [mv.direction for mv in plan.moves] == ["out", "in"]
    assert plan.moves[0].lot_number == "A-77" and plan.moves[1].lot_number == "B-12"
    card = approvals._preview(world.ctx, o.CONTRACT, inp)
    jars = [text for label, text in card["lines"] if label == "Glass Jar"]
    assert jars[0].startswith("Main Warehouse: lot A-77: books 30, counted 28")
    assert jars[1].startswith("Main Warehouse: lot B-12: books 20, counted 23")
    check_card_amounts(card)


def test_lot_required_names_the_lots_on_hand(world):
    world.lots.add("jar", "A-77", "30", expiry=dt.date(2027, 6, 30))
    world.lots.add("jar", "B-12", "20", expiry=dt.date(2027, 3, 31))
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row("Glass Jar", counted=48)))
    assert exc.value.code == "lot_required" and exc.value.data["field"] == "lines.0.lot"
    assert exc.value.message == "Glass Jar needs a lot number on each count line."
    assert exc.value.options == ["Lot B-12 (20 on hand)", "Lot A-77 (30 on hand)"]
    assert [c["ref"] for c in exc.value.data["choices"]] == ["B-12", "A-77"]


def test_lot_unknown_points_at_receiving(world):
    world.lots.add("jar", "A-77", "30")
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row("Glass Jar", counted=48, lot="K-9")))
    assert exc.value.code == "lot_unknown" and exc.value.data["field"] == "lines.0.lot"
    assert "Lot K-9 is not a lot of Glass Jar" in exc.value.message
    assert "Receive found goods of a new lot instead of counting them" in exc.value.message
    assert [c["ref"] for c in exc.value.data["choices"]] == ["A-77"]


def test_lot_on_an_untracked_item_is_refused(world):
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row(counted=48, lot="K-7")))
    assert exc.value.code == "lot_not_tracked" and exc.value.data["field"] == "lines.0.lot"
    assert exc.value.message == "Widget is not tracked by lot, so it takes no lot number (K-7)."


def test_untracked_rest_counts_when_the_pair_holds_only_that(world):
    plan = o.plan_count(world.ctx, inputs(row("Glass Jar", counted=49)))
    assert (plan.observations[0].books_qty, plan.observations[0].difference) == (D(50), D(-1))
    card = approvals._preview(world.ctx, o.CONTRACT, inputs(row("Glass Jar", counted=49)))
    assert dict(card["lines"])["Glass Jar"].startswith("Main Warehouse: no lot: books 50, counted 49")
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row("Glass Jar", counted=50)))
    assert exc.value.code == "count_matches"
    assert exc.value.message == "The count matches the books: 50 Glass Jar (no lot) in Main Warehouse. Nothing to adjust."


def test_duplicate_rule_counts_lots_apart(world):
    world.lots.add("jar", "A-77", "30")
    world.lots.add("jar", "B-12", "20")
    o.plan_count(world.ctx, inputs(row("Glass Jar", counted=28, lot="A-77"), row("Glass Jar", counted=20, lot="B-12")))
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row("Glass Jar", counted=28, lot="A-77"),
                                       row("Glass Jar", counted=29, lot="a-77")))
    assert exc.value.code == "count_duplicate"
    assert exc.value.message == "Glass Jar lot A-77 in Main Warehouse appears twice in that count; give one figure for it."


def test_serial_difference_is_refused_and_a_match_is_fine(world):
    o.plan_count(world.ctx, inputs(row("Widget", counted=49), row("Pump", counted=3)))
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row("Pump", counted=2)))
    assert exc.value.code == "serial_count_unsupported" and exc.value.data["field"] == "lines.0.counted"
    assert exc.value.message == "Pump is tracked by serial number: write off or receive each serial number instead."
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row("Pump", counted=4)))
    assert exc.value.code == "serial_count_unsupported"


def test_zero_and_tiny_counts_in_a_unit(world):
    plan = o.plan_count(world.ctx, inputs(row("Nail", counted=0, unit="carton")))
    assert (plan.observations[0].counted, plan.observations[0].difference) == (D(0), D(-10000))
    plan = o.plan_count(world.ctx, inputs(row("Widget", counted="0.0001", unit="speck")))
    assert (plan.observations[0].counted, plan.observations[0].difference) == (D(0), D(-50))


def test_unknown_and_wrong_category_units(world):
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row("Nail", counted="9.5", unit="crate")))
    assert exc.value.code == "unit_unknown" and exc.value.data["field"] == "lines.0.unit"
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row("Nail", counted="9.5", unit="gram")))
    assert exc.value.code == "unit_wrong_category" and exc.value.data["field"] == "lines.0.unit"


def test_count_line_direct_call_for_one_observation(world):
    line = inputs(row("Widget", counted=48)).lines[0]
    obs = o.count_line(world.ctx, {}, set(), set(), line, 0, TODAY)
    assert (obs.books_qty, obs.counted, obs.difference) == (D(50), D(48), D(-2))
    assert obs.move is not None and (obs.move.qty, obs.move.value) == (D(2), D("24.00"))
    world.lots.add("jar", "A-77", "30")
    with pytest.raises(Refusal) as exc:
        o.count_line(world.ctx, {}, set(), set(), inputs(row("Glass Jar", counted=30)).lines[0], 0, TODAY)
    assert exc.value.code == "lot_required"


def test_old_line_keeps_card_and_posting(world, monkeypatch):
    card = approvals._preview(world.ctx, o.CONTRACT, inputs(row(counted=48)))
    assert dict(card["lines"])["Widget"] == ("Main Warehouse: books 50, counted 48, difference -2 each, "
                                             "value 24.00 USD; moving-average cost")
    assert card["books"] == ["5200 Stock Adjustment: debit 24.00 USD", "1300 Inventory: credit 24.00 USD"]
    check_card_amounts(card)
    movements = prepare_commit(world, monkeypatch, inputs(row(counted=48)))
    result = o.commit_count(world.ctx, inputs(row(counted=48)), "key")
    header, line = [data for _, data in world.conn.inserts]
    assert (line["qty_moved"], line["books_qty"], line["counted_qty"], line["rate"]) == ("2", "50", "48", None)
    assert "lot_id" not in line and "unit" not in line and "unit_qty" not in line
    assert getattr(movements[0], "lot_id", None) is None and getattr(movements[0], "unit", None) is None
    assert result.data["adjustments"] == 1


@pytest.mark.parametrize("currency,rounded", [("JPY", "4"), ("KWD", "4.251")])
def test_count_money_in_yen_and_dinars(world, currency, rounded):
    world.ctx.currency = currency
    world.states[("widget", "wh")].update(qty=D(12), value=D("48") if currency == "JPY" else D("51.012"))
    plan = o.plan_count(world.ctx, inputs(row("Widget", counted=11)))
    assert plan.moves[0].value == D(rounded)
    card = approvals._preview(world.ctx, o.CONTRACT, inputs(row("Widget", counted=11)))
    assert f"value {rounded} {currency}" in dict(card["lines"])["Widget"]
    check_card_amounts(card)


@pytest.mark.parametrize("currency,value,smallest", [("JPY", "1", "1 JPY"), ("KWD", "0.001", "0.001 KWD")])
def test_count_gain_below_the_smallest_unit_names_it(world, currency, value, smallest):
    world.ctx.currency = currency
    world.states[("widget", "wh")].update(qty=D(10), value=D(value))
    with pytest.raises(Refusal) as exc:
        o.plan_count(world.ctx, inputs(row("Widget", counted=11)))
    assert exc.value.code == "receipt_below_minor_unit"
    assert smallest in exc.value.message
