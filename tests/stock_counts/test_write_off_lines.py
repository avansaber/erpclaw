"""Write-offs with lots, serials, units and scans, against in-memory books.

A fake world stands in for the database (as the write-off units do), with
stand-in lot, barcode and unit stores scripted per test. A named lot is taken,
or the lots go in first-expiry order; an expired lot may be written off. A
serial goes one unit at a time; the quantity converts through the unit store.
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
from erpclaw_stock import service as s, write_off as o
from erpclaw_stock.valuation import Group

D = Decimal
TODAY = dt.date(2026, 11, 4)


class FakeLots:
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
    def __init__(self):
        self.units = {"each": ("count", D(1)), "carton": ("count", D(1000))}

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


def inputs(**changes):
    args = {"quantity": "3", **changes}
    if "item" not in changes and "scan" not in changes:
        args["item"] = "Copper Wire"
    return o.WriteOffStock.model_validate(args)


def plain_issue(real):
    """The service's issue with the lot and serial keys set aside: the fake
    world scripts lots itself, so the real issue prices the bare line and the
    write-off carries the lot onto the move."""
    def go(ctx, lines, posting_date, *, lock, first_line=1, sale=False):
        bare = [{key: value for key, value in line.items() if key not in ("lot", "serial")}
                for line in lines]
        return real(ctx, bare, posting_date, lock=lock, first_line=first_line)
    return go


class ResultRows:
    def __init__(self, first=None, scalar=None): self.first_value, self.scalar = first, scalar
    def first(self): return self.first_value
    def scalar_one(self): return self.scalar
    def scalar_one_or_none(self): return self.scalar
    def scalars(self): return iter(self.scalar or [])


class Boundaries:
    def __init__(self):
        self.events, self.inserts, self.read_set, self.mapping_queries = [], [], [], []
        self.card_status, self.card_contract, self.outcome = "consumed", o.NAME, None
    def execute(self, stmt):
        if isinstance(stmt, Insert):
            self.events.append("insert:" + stmt.table.name)
            self.inserts.append((stmt.table.name, stmt.compile().params))
            return ResultRows()
        text = str(stmt)
        if "approval.contract" in text:
            return ResultRows(SimpleNamespace(status=self.card_status, contract=self.card_contract))
        if "operation_outcome.key" in text: return ResultRows(self.outcome)
        if "approval.read_set_json" in text:
            return ResultRows(scalar=json.dumps([[table, key, "digest"] for table, key in self.read_set]))
        if "FROM stock_bin" in text: return ResultRows()  # the books hold no bins
        if "account_map.id" in text:
            self.mapping_queries.append(stmt)
            return ResultRows(scalar=["map-inv", "map-loss"])
        raise AssertionError("Unexpected SQL boundary: " + text)


@pytest.fixture
def world(monkeypatch):
    conn = Boundaries()
    ctx = SimpleNamespace(conn=conn, company_id="co", company_name="Test Books", currency="USD", today=TODAY,
                          extra={"commit": "approval"})
    items = {"wire": dict(id="wire", name="Copper Wire", kind="stock", unit="m", standard_rate=D("999")),
             "jar": dict(id="jar", name="Glass Jar", kind="stock", unit="each", standard_rate=D("5"),
                         lot_tracked=True, lot_required_on="none"),
             "pump": dict(id="pump", name="Pump", kind="stock", unit="each", standard_rate=D("180"),
                          serial_tracked=True),
             "nail": dict(id="nail", name="Nail", kind="stock", unit="each", standard_rate=D("1"))}
    whs = [{"id": "wh", "name": "Main Warehouse", "account_id": "inv", "company_id": "co", "is_default": True},
           {"id": "shop", "name": "Shop Warehouse", "account_id": "inv", "company_id": "co", "is_default": False}]
    stocks = {key: dict(id="stock-" + key, item_id=key, method="moving_average",
                        default_warehouse_id="wh") for key in items}
    states = {("wire", "wh"): dict(qty=D(65), value=D("488.75"), last_date=dt.date(2026, 1, 1), head="head",
                                   groups=[Group("g1", D(40), D("290.00")), Group("g2", D(25), D("198.75"))]),
              ("jar", "wh"): dict(qty=D(50), value=D("250.00"), last_date=dt.date(2026, 1, 1), head="head-jar",
                                  groups=[]),
              ("pump", "wh"): dict(qty=D(3), value=D("540.00"), last_date=dt.date(2026, 1, 1), head="head-pump",
                                   groups=[]),
              ("nail", "wh"): dict(qty=D(10000), value=D("300.00"), last_date=dt.date(2026, 1, 1),
                                   head="head-nail", groups=[])}
    def state(iid, wid):
        return states.get((iid, wid), dict(qty=D(0), value=D(0), last_date=dt.date(2026, 1, 1), head=None,
                                           groups=[]))
    inv = {"id": "inv", "number": "1300", "name": "Inventory", "frozen": False}
    loss = {"id": "loss", "number": "5210", "name": "Inventory Write-offs", "frozen": False}
    period = {"id": "period", "fiscal_year_id": "fy", "status": "open"}
    monkeypatch.setattr(masters, "find_item",
                        lambda ctx, said: masters._match(list(items.values()), said, "item", plural=True))
    monkeypatch.setattr(s, "stock_item", lambda ctx, iid: dict(stocks[iid]))
    monkeypatch.setattr(s, "warehouses", lambda ctx: whs)
    monkeypatch.setattr(s, "warehouse", lambda ctx, wid: copy.deepcopy(next(w for w in whs if w["id"] == wid)))
    monkeypatch.setattr(s, "on_hand", lambda ctx, iid, wid: (state(iid, wid)["qty"], state(iid, wid)["value"]))
    monkeypatch.setattr(ledger, "open_period", lambda ctx, when: dict(period))
    def pair(ctx, pairs, item_id, warehouse_id, when, *, lock, dated=True):
        st = state(item_id, warehouse_id)
        head = dict(id=st["head"], qty=st["qty"], value=st["value"], last_date=st["last_date"],
                    last_seq=2) if st["head"] else None
        p = s.Pair(copy.deepcopy(stocks[item_id]),
                   copy.deepcopy(next(x for x in whs if x["id"] == warehouse_id)),
                   "inv", head, st["qty"], st["value"], copy.deepcopy(st["groups"]))
        if dated:
            s.check_date(ctx, when, head)
        return p
    monkeypatch.setattr(s, "_pair", pair)
    monkeypatch.setattr(s, "_inventory_account_row", lambda *a: dict(inv))
    def role(ctx, name):
        assert name == "stock_write_off"
        return dict(loss)
    monkeypatch.setattr(ledger, "account_by_type", role)
    def check(ctx, when, kind, vid, lines):
        assert kind == "stock_write_off" and lines
        conn.events.append("preflight")
        return lines
    monkeypatch.setattr(ledger, "check_post", check)
    monkeypatch.setattr(o.integration, "system_of_record", lambda ctx, area: ("native", None))
    def no_map(*args): raise AssertionError("No external mapping should be requested")
    monkeypatch.setattr(o.integration, "account_codes", no_map)
    monkeypatch.setattr(REGISTRY, "contract_plugin", {o.NAME: "stock"})
    monkeypatch.setattr(approvals, "row_digest", lambda *a: "digest")
    authority = RecordedApproval(ctx, lambda: SimpleNamespace(status=conn.card_status,
                                                              contract=conn.card_contract, company_id="co"),
                                 lambda: conn.outcome)
    authority.wrap(monkeypatch, o, "commit_write_off")
    lots, codes, units = FakeLots(), FakeBarcodes(items), FakeUnits()
    monkeypatch.setattr(o, "find_lot", lots.lookup)
    monkeypatch.setattr(o, "lots_on_hand", lots.on_hand)
    monkeypatch.setattr(o, "resolve_barcode", codes.resolve_barcode)
    monkeypatch.setattr(o, "scan_line", codes.scan_line)
    monkeypatch.setattr(o, "stock_quantity", units.stock_quantity)
    monkeypatch.setattr(s, "_issue_moves", plain_issue(s._issue_moves))
    world = SimpleNamespace(ctx=ctx, authority=authority, conn=conn, items=items, stocks=stocks, whs=whs,
                            states=states, state=state, inventory=inv, counter=loss, period=period,
                            lots=lots, codes=codes, units=units)
    codes.stick("5901234123457", "wire")
    return world


def prepare_commit(world, monkeypatch, inp):
    world.conn.read_set = o.write_off_read_set(world.ctx, inp)
    world.conn.events.clear()
    def number(ctx, series, when):
        assert series == "SW" and when == (inp.date or TODAY)
        world.conn.events.append("number")
        return "SW-2026-00001"
    monkeypatch.setattr(o, "next_number", number)
    movements = []
    def entry(ctx, mv, when, kind, vid):
        assert kind == "stock_write_off" and mv.direction == "out"
        movements.append(mv)
        world.conn.events.append("entry")
        return "stock-entry-" + str(mv.line_no)
    monkeypatch.setattr(s, "_entry_id", entry)
    def post(ctx, when, kind, vid, lines, **kw):
        assert kind == "stock_write_off" and lines and kw == {"operation_key": "key"}
        world.conn.events.append("post")
    monkeypatch.setattr(ledger, "post", post)
    return movements


def test_write_off_by_named_lot_takes_that_lot(world, monkeypatch):
    world.lots.add("jar", "A-77", "30", expiry=dt.date(2027, 6, 30))
    world.lots.add("jar", "B-12", "20", expiry=dt.date(2027, 3, 31))
    inp = inputs(item="Glass Jar", quantity="5", lot="A-77")
    plan = o.plan_write_off(world.ctx, inp)
    assert len(plan.moves) == 1 and (plan.moves[0].qty, plan.moves[0].value) == (D(5), D("25.00"))
    assert plan.moves[0].lot_number == "A-77"
    card = approvals._preview(world.ctx, o.CONTRACT, inp)
    lines = dict(card["lines"])
    assert lines["Lot A-77"] == "5 each from lot A-77, expiring 30 Jun 2027"
    assert lines["Glass Jar"] == "5 each from Main Warehouse (50 on hand)"
    check_card_amounts(card)
    movements = prepare_commit(world, monkeypatch, inp)
    o.commit_write_off(world.ctx, inp, "key")
    assert movements[0].lot_id == "lot-jar-A-77"


def test_write_off_takes_an_expired_lot(world):
    world.lots.add("jar", "OLD-1", "50", expiry=dt.date(2026, 1, 1))
    plan = o.plan_write_off(world.ctx, inputs(item="Glass Jar", quantity="5", lot="OLD-1"))
    assert plan.moves[0].lot_number == "OLD-1"
    card = approvals._preview(world.ctx, o.CONTRACT, inputs(item="Glass Jar", quantity="5", lot="OLD-1"))
    assert dict(card["lines"])["Lot OLD-1"] == "5 each from lot OLD-1, expiring 1 Jan 2026"


def test_write_off_without_a_lot_picks_first_expiry(world, monkeypatch):
    world.lots.add("jar", "A-77", "30", expiry=dt.date(2027, 6, 30))
    world.lots.add("jar", "B-12", "20", expiry=dt.date(2027, 3, 31))
    seen = {}
    real_issue = s._issue_moves
    def pick_issue(ctx, lines, posting_date, *, lock, first_line=1, sale=False):
        assert sale is False
        seen.update(lines[0])
        assert "lot" not in lines[0]
        moves = real_issue(ctx, [{**lines[0], "qty": D(20)}], posting_date, lock=lock, first_line=first_line)
        first, second = moves[0], copy.copy(moves[0])
        first.qty, first.value = D(20), D("100.00")
        second.qty, second.value = D(10), D("50.00")
        first.lot_id, first.lot_number, first.lot_expiry = "lot-jar-B-12", "B-12", dt.date(2027, 3, 31)
        second.lot_id, second.lot_number, second.lot_expiry = "lot-jar-A-77", "A-77", dt.date(2027, 6, 30)
        return [first, second]
    monkeypatch.setattr(s, "_issue_moves", pick_issue)
    inp = inputs(item="Glass Jar", quantity="30")
    plan = o.plan_write_off(world.ctx, inp)
    assert [(mv.qty, mv.lot_number) for mv in plan.moves] == [(D(20), "B-12"), (D(10), "A-77")]
    assert seen["qty"] == D(30)
    card = approvals._preview(world.ctx, o.CONTRACT, inp)
    assert [label for label, _ in card["lines"]] == ["Company", "Date", "Glass Jar", "Lot B-12", "Lot A-77",
                                                    "Reason", "Stock cost", "Accounting destination"]
    assert dict(card["lines"])["Glass Jar"] == "30 each from Main Warehouse (50 on hand)"
    assert dict(card["lines"])["Stock cost"] == "Moving average: 150.00 USD"
    check_card_amounts(card)
    prepare_commit(world, monkeypatch, inp)
    result = o.commit_write_off(world.ctx, inp, "key")
    rows = [data for name, data in world.conn.inserts if name == "stock_voucher_line"]
    assert [row["line_no"] for row in rows] == [1, 2]
    assert [row["qty_moved"] for row in rows] == ["20", "10"]
    assert result.data["voucher_type"] == "stock_write_off"
    assert result.amounts[0].value == "150.00"


def test_write_off_short_and_unknown_lots(world):
    world.lots.add("jar", "A-77", "3")
    with pytest.raises(Refusal) as exc:
        o.plan_write_off(world.ctx, inputs(item="Glass Jar", quantity="5", lot="A-77"))
    assert exc.value.code == "lot_short" and exc.value.data["field"] == "lot"
    assert exc.value.message == "Lot A-77 of Glass Jar holds 3 in Main Warehouse, less than 5."
    with pytest.raises(Refusal) as exc:
        o.plan_write_off(world.ctx, inputs(item="Glass Jar", quantity="5", lot="K-9"))
    assert exc.value.code == "lot_short"
    assert exc.value.message == "Lot K-9 of Glass Jar holds 0 in Main Warehouse, less than 5."
    with pytest.raises(Refusal) as exc:
        o.plan_write_off(world.ctx, inputs(quantity="5", lot="K-7"))
    assert exc.value.code == "lot_not_tracked" and exc.value.data["field"] == "lot"
    assert exc.value.message == "Copper Wire is not tracked by lot, so it takes no lot number (K-7)."


def test_short_books_win_over_lot_and_serial_rules(world):
    world.lots.add("jar", "A-77", "3")
    with pytest.raises(Refusal) as exc:
        o.plan_write_off(world.ctx, inputs(item="Glass Jar", quantity="60", lot="K-9"))
    assert exc.value.code == "insufficient_stock"
    with pytest.raises(Refusal) as exc:
        o.plan_write_off(world.ctx, inputs(item="Glass Jar", quantity="60", lot="A-77"))
    assert exc.value.code == "insufficient_stock"
    with pytest.raises(Refusal) as exc:
        o.plan_write_off(world.ctx, inputs(quantity="66", lot="K-7"))
    assert exc.value.code == "insufficient_stock"


def test_write_off_by_serial_carries_it(world, monkeypatch):
    seen = {}
    real_issue = s._issue_moves
    def spy_issue(ctx, lines, posting_date, *, lock, first_line=1, **kw):
        seen.update(lines[0])
        return real_issue(ctx, [{k: v for k, v in lines[0].items() if k in ("item", "warehouse", "qty")}],
                        posting_date, lock=lock, first_line=first_line)
    monkeypatch.setattr(s, "_issue_moves", spy_issue)
    inp = inputs(item="Pump", quantity="1", serial="P-102")
    plan = o.plan_write_off(world.ctx, inp)
    assert seen["serial"] == "P-102" and plan.serial == "P-102"
    assert (plan.moves[0].qty, plan.moves[0].value) == (D(1), D("180.00"))
    card = approvals._preview(world.ctx, o.CONTRACT, inp)
    assert [label for label, _ in card["lines"]] == ["Company", "Date", "Pump", "Serial P-102", "Reason",
                                                    "Stock cost", "Accounting destination"]
    assert dict(card["lines"])["Serial P-102"] == "P-102"
    check_card_amounts(card)
    with pytest.raises(Refusal) as exc:
        o.plan_write_off(world.ctx, inputs(quantity="1", serial="S-1"))
    assert exc.value.code == "serial_not_tracked" and exc.value.data["field"] == "serial"
    assert exc.value.message == "Copper Wire is not tracked by serial number, so it takes none (S-1)."


def test_write_off_serial_takes_one_unit(world):
    with pytest.raises(Refusal) as exc:
        o.plan_write_off(world.ctx, inputs(item="Pump", quantity="2", serial="P-102"))
    assert exc.value.code == "serial_quantity" and exc.value.data["field"] == "quantity"
    assert exc.value.message == "Serial P-102 is one unit: give quantity 1."
    assert exc.value.data["serial"] == "P-102"
    assert world.conn.events == []
    plan = o.plan_write_off(world.ctx, inputs(item="Pump", quantity="1", serial="P-102"))
    assert (plan.moves[0].qty, plan.moves[0].value) == (D(1), D("180.00"))
    plan = o.plan_write_off(world.ctx, inputs(item="Pump", quantity="0.001", unit="carton", serial="P-102"))
    assert plan.moves[0].qty == D(1)
    with pytest.raises(Refusal) as exc:
        o.plan_write_off(world.ctx, inputs(item="Pump", quantity="0.002", unit="carton", serial="P-102"))
    assert exc.value.code == "serial_quantity"
    with pytest.raises(Refusal) as exc:
        o.plan_write_off(world.ctx, inputs(quantity="2", serial="S-1"))
    assert exc.value.code == "serial_not_tracked"
    with pytest.raises(Refusal) as exc:
        o.plan_write_off(world.ctx, inputs(item="Pump", quantity="4", serial="P-102"))
    assert exc.value.code == "insufficient_stock"


def test_write_off_in_cartons_converts(world):
    plan = o.plan_write_off(world.ctx, inputs(item="Nail", quantity="2", unit="carton"))
    assert (plan.unit, plan.unit_qty) == ("carton", D(2))
    assert (plan.moves[0].qty, plan.moves[0].value) == (D(2000), D("60.00"))
    assert (plan.moves[0].unit, plan.moves[0].unit_qty) == ("carton", D(2))
    card = approvals._preview(world.ctx, o.CONTRACT, inputs(item="Nail", quantity="2", unit="carton"))
    assert dict(card["lines"])["Nail"] == "2 carton (2000 each) from Main Warehouse (10000 on hand)"
    check_card_amounts(card)
    with pytest.raises(Refusal) as exc:
        o.plan_write_off(world.ctx, inputs(item="Nail", quantity="2", unit="crate"))
    assert exc.value.code == "unit_unknown" and exc.value.data["field"] == "unit"


def test_write_off_by_scan_equals_typed(world):
    scanned = o.plan_write_off(world.ctx, inputs(scan="5901234123457", quantity="3"))
    typed = o.plan_write_off(world.ctx, inputs(quantity="3"))
    assert (scanned.moves[0].qty, scanned.moves[0].value) == (typed.moves[0].qty, typed.moves[0].value)
    assert (approvals._preview(world.ctx, o.CONTRACT, inputs(scan="5901234123457", quantity="3"))["lines"]
            == approvals._preview(world.ctx, o.CONTRACT, inputs(quantity="3"))["lines"])
    with pytest.raises(Refusal) as exc:
        o.plan_write_off(world.ctx, inputs(scan="123", quantity="3"))
    assert exc.value.code == "scan_unknown" and exc.value.data["field"] == "scan"
    with pytest.raises(Refusal) as exc:
        o.plan_write_off(world.ctx, o.WriteOffStock.model_validate({"quantity": "3"}))
    assert exc.value.code == "item_or_scan_required" and exc.value.data["field"] == "item"


def test_old_write_off_keeps_card_and_posting(world, monkeypatch):
    card = approvals._preview(world.ctx, o.CONTRACT, inputs())
    lines = dict(card["lines"])
    assert lines["Copper Wire"] == "3 m from Main Warehouse (65 on hand)"
    assert lines["Stock cost"] == "Moving average: 22.56 USD"
    assert card["books"] == ["5210 Inventory Write-offs: debit 22.56 USD", "1300 Inventory: credit 22.56 USD"]
    check_card_amounts(card)
    prepare_commit(world, monkeypatch, inputs())
    result = o.commit_write_off(world.ctx, inputs(), "key")
    header, line = [data for _, data in world.conn.inserts]
    assert line["qty_moved"] == "3" and line["direction"] == "out"
    assert "lot_id" not in line and "unit" not in line and "unit_qty" not in line
    assert result.text == ("Wrote off 3 m of Copper Wire from Main Warehouse: 22.56 USD at book cost, "
                           "SW-2026-00001, dated 4 Nov 2026.")


@pytest.mark.parametrize("currency,value,smallest", [("JPY", "10", "1 JPY"), ("KWD", "0.010", "0.001 KWD")])
def test_write_off_money_in_yen_and_dinars(world, currency, value, smallest):
    world.ctx.currency = currency
    world.states[("wire", "wh")].update(qty=D(10), value=D(value))
    plan = o.plan_write_off(world.ctx, inputs(quantity="1"))
    assert plan.moves[0].value == (D(1) if currency == "JPY" else D("0.001"))
    card = approvals._preview(world.ctx, o.CONTRACT, inputs(quantity="1"))
    assert f"Moving average: {plan.moves[0].value} {currency}" in dict(card["lines"])["Stock cost"]
    check_card_amounts(card)
    world.states[("wire", "wh")].update(qty=D(10), value=D(value) / 10)
    plan = o.plan_write_off(world.ctx, inputs(quantity="1"))
    assert plan.moves[0].value == 0 and plan.lines == []
    card = approvals._preview(world.ctx, o.CONTRACT, inputs(quantity="1"))
    assert dict(card["lines"])["Accounting destination"] == "No ledger posting"
    assert smallest in card["books"][0]
