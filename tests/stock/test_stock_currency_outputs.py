"""Currency inventory at the stock caller boundary, in yen and Kuwaiti dinars.

The manifest inventory is exact: adding an operation requires classifying its
outputs here. Decimal valuation primitives and database rows are internal, not
wire outputs. The inactive goods-received backend is exercised through a test-only
contract and real approvals; its reversal uses the registered public contract.
Unit prices retain their documented stored precision (up to four places);
posted amounts, including zero, use the books' minor unit.
"""
from dataclasses import asdict
from datetime import date
from decimal import Decimal
import os
import re

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError

from erpclaw_core import approval_scope, approvals, ledger, models as m
from erpclaw_core.common import new_id
from erpclaw_core.contracts import Input, WriteContract, check_card_amounts
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import MANIFEST, PLUGIN
from erpclaw_stock import cancellation, count_sheets, count_stock, goods_received, moves, opening_stock
from erpclaw_stock import landed_cost, landed_cost_reversal, reverse_goods_received, service as stock, write_off
from erpclaw_stock.entry_posting import entry_posting_lines
from service_plugins import install
from stock_fixtures import Books, consumer
from stock_setup_fixtures import SERVICES as SETUP_SERVICES, all_cases as setup_cases
from stock_setup_producer import SetupBooks, consumer as setup_consumer
from conftest import PG_URL, file_books
from conftest import IS_SQLITE_RUN, empty_books
from erpclaw_core.db import create_all
from erpclaw_core.setup import create_company



DAY = date(2026, 10, 20)
SCALES = {"USD": 2, "JPY": 0, "KWD": 3}
# Paths name every monetary output, not quantities, account numbers or IDs.
SERVICE_MONEY = {
    "plan_position_stock": ("lines[].debit", "details[].rate", "details[].value"),
    "write_position_stock": (),
    "preview_opening_stock": ("total", "details[].rate", "details[].value", "lines[].debit", "lines[].credit"),
    "make_opening_stock": ("total", "details[].rate", "details[].value", "lines[].debit", "lines[].credit"),
    "stock_on_hand": ("warehouses[].value",),
    "stock_items": (),
    "entry_marks": (),
    "serial_status": (),
    "voucher_serials": (),
    "choose_warehouse": (),
    "preview_issue": ("lines[].cost", "ledger_lines[].debit", "ledger_lines[].credit"),
    "issue": ("lines[].cost", "ledger_lines[].debit", "ledger_lines[].credit"),
    "preview_return": ("cost", "ledger_lines[].debit", "ledger_lines[].credit"),
    "return_in": ("cost", "ledger_lines[].debit", "ledger_lines[].credit"),
    "returnable": (),
    "preview_reverse": ("mirror_entries[].value", "mirror_entries[].value_after", "contribution[].net"),
    "reverse_movements": ("contribution[].net",),
    "list_warehouses": (),
    "preview_create_warehouse": (),
    "create_warehouse": (),
    "preview_make_stock_item": (),
    "make_stock_item": (),
    "voucher_numbers": (),
    "preview_receive": ("lines[].value", "ledger_lines[].debit", "ledger_lines[].credit"),
    "receive_in": ("lines[].value", "ledger_lines[].debit", "ledger_lines[].credit"),
    "preview_return_out": ("cost", "receipt_cost", "ledger_lines[].debit", "ledger_lines[].credit"),
    "return_out": ("cost", "receipt_cost", "ledger_lines[].debit", "ledger_lines[].credit"),
    "goods_receipts": ("receipts[].total", "receipts[].lines[].value"),
    "receipt_of_voucher": (),
    "count_sheet_model": (),
    "move_note_model": (),
    "due_work": (),
    "free_quantity": (),
    "open_reservations": (),
    "receipt_warehouse": (),
    "stock_outflow": (),
    "resolve_barcode": (),
    "item_barcodes": (),
    "landed_costs_of_bill": (),
    "find_bin": (),
    "bin_quantities": ("value", "unassigned_value", "bins[].value"),
    "preview_bin_move": ("value",),
    "move_bin_stock": ("value",),
    "preview_make_bin": (),
    "make_bin": (),
    "preview_change_bin": (),
    "change_bin": (),
    "warehouse_bins": (),
    "lots_on_hand": (),
    "serials_on_hand": (),
    "consume": ("lines[].cost", "ledger_lines[].debit", "ledger_lines[].credit"),
    "preview_consume": ("lines[].cost", "ledger_lines[].debit", "ledger_lines[].credit"),
    "receive_at_value": ("line.value", "ledger_lines[].debit", "ledger_lines[].credit"),
    "preview_receive_at_value": ("line.value", "ledger_lines[].debit", "ledger_lines[].credit"),
    "reverse_consumed": ("contribution[].net",),
    "preview_reverse_consumed": ("mirror_entries[].value", "mirror_entries[].value_after", "contribution[].net"),
}
CONTRACTS = {
    "record_opening_stock": opening_stock,
    "write_off_stock": write_off,
    "record_stock_count": count_stock,
    "cancel_stock_movement": cancellation,
    # The contract declares value; its Result carries Shown's currency-bearing amount.
    "reverse_goods_received": reverse_goods_received,
    "record_goods_received": goods_received,
    "move_stock": moves,
    # Store requests carry quantities and no money; the test checks them by name.
    "request_stock": None,
    "get_stock_request": None,
    # Categories post nothing; the catalog shows each item's stored price and its quantity on hand.
    "set_item_category": None,
    "list_catalog": None,
    # Warehouses post nothing; the list shows each warehouse's value on hand.
    "add_warehouse": None,
    "change_warehouse": None,
    "list_warehouses": None,
    # Barcodes post nothing; a scan names the item and its unit.
    "add_barcode": None,
    "remove_barcode": None,
    # Count plans post nothing; the card freezes the books' figures but declares no approval amount.
    "plan_stock_count": None,
    # A default bin posts nothing; its card names the item, the warehouse and the bin.
    "set_default_bin": None,
    # A count sheet posts its differences at book cost.
    "record_count_sheet": count_sheets,
    # Reservations post nothing; their cards show quantities only.
    "reserve_stock": None,
    "release_reservation": None,
    # A landed cost posts its on-hand share to stock; the list shows each line's split.
    "add_landed_cost": landed_cost,
    "list_landed_costs": None,
    # A landed cost's reversal posts its on-hand share back from stock to freight.
    "reverse_landed_cost": landed_cost_reversal,
    # The stock views post nothing; they show quantities, values and the gap to the books.
    "list_stock": None,
    "stock_vs_books": None,
    # Traces post nothing; they show each document's quantities in and out.
    "trace_lot": None,
    "get_serial": None,
}
DELIVERIES = {
    "record_goods_received": goods_received,
}


def test_public_output_inventory_matches_manifest():
    assert {s.name for s in PLUGIN.services} == set(SERVICE_MONEY)
    assert {s.name: s.effect for s in MANIFEST.services} == {s.name: s.effect for s in PLUGIN.services}
    assert {c.name for c in PLUGIN.contracts} == set(CONTRACTS)
    assert MANIFEST.contracts == {c.name: c.effect for c in PLUGIN.contracts}
    assert SETUP_SERVICES == {name for name, fields in SERVICE_MONEY.items() if not fields} - {
        "stock_items", "entry_marks", "returnable", "choose_warehouse", "write_position_stock", "voucher_numbers", "count_sheet_model",
        "move_note_model", "due_work", "free_quantity", "open_reservations", "receipt_warehouse", "receipt_of_voucher",
        "stock_outflow", "resolve_barcode",
        "item_barcodes",
        "landed_costs_of_bill", "find_bin",
        "preview_make_bin", "make_bin", "preview_change_bin", "change_bin", "warehouse_bins", "lots_on_hand",
        "serials_on_hand", "serial_status", "voucher_serials"}
    assert {name: MANIFEST.contracts[name] for name in DELIVERIES} == {"record_goods_received": "write"}
    assert goods_received.CONTRACT.effect == "write"
    assert (goods_received.CONTRACT.commit.__module__, goods_received.CONTRACT.commit.__name__) == (
        goods_received.commit_public_goods_received.__module__, goods_received.commit_public_goods_received.__name__)
    quantity_only = {"request_stock": (), "get_stock_request": ("requested", "sent")}
    assert {c.name: c.amounts for c in PLUGIN.contracts if c.name in quantity_only} == quantity_only
    assert {c.name: c.moves_money for c in PLUGIN.contracts if c.name == "request_stock"} == {
        "request_stock": False}
    catalog = {"set_item_category": (), "list_catalog": ("price", "on_hand")}
    assert {c.name: c.amounts for c in PLUGIN.contracts if c.name in catalog} == catalog
    assert {c.name: c.moves_money for c in PLUGIN.contracts if c.name == "set_item_category"} == {
        "set_item_category": False}
    warehouses = {"add_warehouse": (), "change_warehouse": (), "list_warehouses": ("value",)}
    assert {c.name: c.amounts for c in PLUGIN.contracts if c.name in warehouses} == warehouses
    assert {c.name: c.moves_money for c in PLUGIN.contracts if c.name in warehouses
            and c.name != "list_warehouses"} == {"add_warehouse": False, "change_warehouse": False}
    barcodes = {"add_barcode": (), "remove_barcode": ()}
    assert {c.name: c.amounts for c in PLUGIN.contracts if c.name in barcodes} == barcodes
    assert {c.name: c.moves_money for c in PLUGIN.contracts if c.name in barcodes} == {
        "add_barcode": False, "remove_barcode": False}
    plans = {"plan_stock_count": ()}
    assert {c.name: c.amounts for c in PLUGIN.contracts if c.name in plans} == plans
    assert {c.name: c.moves_money for c in PLUGIN.contracts if c.name in plans} == {
        "plan_stock_count": False}
    defaults = {"set_default_bin": ()}
    assert {c.name: c.amounts for c in PLUGIN.contracts if c.name in defaults} == defaults
    assert {c.name: c.moves_money for c in PLUGIN.contracts if c.name in defaults} == {"set_default_bin": False}
    traces = {"trace_lot": ("in", "out"), "get_serial": ("in", "out")}
    assert {c.name: c.amounts for c in PLUGIN.contracts if c.name in traces} == traces
    views = {"list_stock": ("on_hand", "reserved", "available", "on_orders", "free_after_orders", "value",
                            "lot_on_hand", "no_lot_on_hand", "average_cost"),
             "stock_vs_books": ("ledger", "stock_value", "gap")}
    assert {c.name: c.amounts for c in PLUGIN.contracts if c.name in views} == views
    reservations = {"reserve_stock": (), "release_reservation": ()}
    assert {c.name: c.amounts for c in PLUGIN.contracts if c.name in reservations} == reservations
    assert {c.name: c.moves_money for c in PLUGIN.contracts if c.name in reservations} == {
        "reserve_stock": False, "release_reservation": False}
    landed = {"add_landed_cost": ("charge", "to_stock", "to_cost_of_goods"),
              "list_landed_costs": ("share", "on_hand_share", "sold_share"),
              "reverse_landed_cost": ("back_to_freight", "from_stock", "from_cost_of_goods")}
    assert {c.name: c.amounts for c in PLUGIN.contracts if c.name in landed} == landed
    assert {c.name: c.moves_money for c in PLUGIN.contracts if c.name in ("add_landed_cost", "reverse_landed_cost")} == {
        "add_landed_cost": True, "reverse_landed_cost": True}
    assert {c.amounts for c in PLUGIN.contracts if c.name not in quantity_only | catalog | barcodes | plans | defaults | traces | views | reservations | landed | {
        "add_warehouse": (), "change_warehouse": ()}} == {("value",)}


@pytest.fixture
def pg_engine(request):
    """Skip only a genuinely unreachable PostgreSQL, before the destructive fixture."""
    probe = create_engine(PG_URL)
    try:
        with probe.connect():
            pass
    except OperationalError:
        pytest.skip("Disposable PostgreSQL is unavailable in this jail")
    finally:
        probe.dispose()
    return request.getfixturevalue("engine")


@pytest.fixture(params=["JPY", "KWD"])
def currency(request):
    return request.param


@pytest.fixture(params=["moving_average", "fifo"])
def method(request):
    return request.param


def books_case(currency, method):
    return {
        "name": "stock currency outputs", "books": {
            "currency": currency,
            "warehouses": {"@wh:main": {"name": "Main Store", "account": "@acct:inv"}},
            "items": {"@item:wire": {"method": method}},
            "default_warehouse": "@wh:main",
        }, "before": [],
    }


def seed(books, *, qty="12.5", rate="4.25"):
    books.apply([{"op": "receive", "voucher": "@v:receipt", "item": "@item:wire",
                  "warehouse": "@wh:main", "qty": qty, "rate": rate, "date": DAY.isoformat()}])


def money_errors(row, field, currency, path):
    """A string plus sibling currency or a currency-bearing value object is legal."""
    value = row[field]
    carried = value.get("currency") if isinstance(value, dict) else row.get("currency")
    value = value.get("value") if isinstance(value, dict) else value
    errors = []
    if carried != currency:
        errors.append(f"{path}: currency {carried!r}, expected books currency {currency}")
    pattern = r"-?\d+" + (rf"\.\d{{{SCALES[currency]}}}" if SCALES[currency] else "")
    if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
        errors.append(f"{path}: {value!r} is not a decimal string at scale {SCALES[currency]}")
    return errors


def field_rows(out, path):
    prefix, dot, tail = path.partition(".")
    if not dot:
        yield out, prefix
    else:
        assert prefix.endswith("[]"), path
        rows = out[prefix[:-2]]
        assert rows, f"{path} was vacuously empty"
        for row in rows:
            yield from field_rows(row, tail)


def assert_money_fields(out, paths, currency):
    errors = [error for path in paths for row, field in field_rows(out, path)
              for error in money_errors(row, field, currency, path)]
    assert not errors, "\n".join(errors)


@pytest.mark.parametrize("operation", [name for name, fields in SERVICE_MONEY.items() if fields and name not in {
    "plan_position_stock", "preview_opening_stock", "make_opening_stock", "preview_receive", "receive_in",
    "preview_return_out", "return_out", "goods_receipts", "bin_quantities", "preview_bin_move", "move_bin_stock",
    "consume", "preview_consume", "receive_at_value", "preview_receive_at_value", "reverse_consumed",
    "preview_reverse_consumed"}])
def test_service_money_outputs(pg_engine, monkeypatch, currency, method, operation):
    pg_engine = file_books(pg_engine)
    create_all(pg_engine)
    _case = books_case(currency, method)
    create_company(pg_engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    install(monkeypatch, pg_engine, consumer())
    books = Books(pg_engine, _case)
    seed(books)
    issue = {"voucher_type": "sales_invoice", "voucher": "@v:sale", "posting_date": DAY.isoformat(),
             "lines": [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "2.5"}]}
    if operation in {"preview_return", "return_in", "preview_reverse", "reverse_movements"}:
        books.call("issue", issue, write=True)
    if operation == "stock_on_hand":
        inp = {"item": "@item:wire"}
    elif operation in {"preview_issue", "issue"}:
        inp = issue
    elif operation in {"preview_return", "return_in"}:
        inp = {"voucher_type": "sales_credit_note", "voucher": "@v:return", "posting_date": DAY.isoformat(),
               "original": {"voucher": "@v:sale", "line": 1}, "qty": "2.5"}
    else:
        inp = {"original": {"voucher_type": "sales_invoice", "voucher": "@v:sale"},
               "reversal_date": DAY.isoformat()}
        if operation == "reverse_movements":
            inp["reversal"] = {"voucher_type": "sales_invoice:reversal", "voucher": "@v:reversal"}
    out = books.call(operation, inp, write=operation in {"issue", "return_in", "reverse_movements"})
    assert_money_fields(out, SERVICE_MONEY[operation], currency)
    expected = {"stock_on_hand": {"JPY": "53", "KWD": "53.125"}}.get(
        operation, {"JPY": "11", "KWD": "10.625"})[currency]
    path = SERVICE_MONEY[operation][0]
    values = [row[field] for row, field in field_rows(out, path)]
    values = [v["value"] if isinstance(v, dict) else v for v in values]
    assert any(Decimal(v).copy_abs() == Decimal(expected) for v in values)


@pytest.mark.parametrize("currency,rate,value", [("USD", "4.25", "53.13"),
                                                  ("JPY", "4", "50"), ("KWD", "4.251", "53.138")])
def test_opening_plan_money_outputs(pg_engine, monkeypatch, currency, rate, value):
    from erpclaw_core.plugins import call_service

    pg_engine = file_books(pg_engine)
    create_all(pg_engine)
    _case = books_case(currency, "moving_average")
    create_company(pg_engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    install(monkeypatch, pg_engine, consumer())
    books = Books(pg_engine, _case)
    with pg_engine.begin() as conn:
        out = call_service(books.ctx(conn), "core", "stock.plan_position_stock", {"lines": [{
            "item": "Wire", "warehouse": "Main Store", "quantity": "12.5", "rate": rate}]})
    assert out["currency"] == currency
    for path in SERVICE_MONEY["plan_position_stock"]:
        for row, field in field_rows(out, path):
            assert not money_errors({**row, "currency": out["currency"]}, field, currency, path)
    assert out["lines"][0]["debit"] == value
    assert out["details"][0]["rate"] == rate
    assert out["details"][0]["value"] == value


@pytest.mark.parametrize("operation", ["receive", "ledger_lines"])
def test_receipt_and_posting_outputs(pg_engine, currency, method, operation):
    books = Books(pg_engine, books_case(currency, method))
    trusted = stock.Trusted("currency output receipt")
    with pg_engine.begin() as conn:
        ctx = books.ctx(conn)
        if operation == "receive":
            out = stock.receive(ctx, books.sym("@v:receipt"), books.sym("@item:wire"), books.sym("@wh:main"),
                                "12.5", "4.25", DAY, trusted=trusted)
            trusted.verify(ctx)
            fields = ("value", "ledger_lines[].debit", "ledger_lines[].credit")
        else:
            move = stock._receipt_move(ctx, books.sym("@item:wire"), books.sym("@wh:main"), "12.5", "4.25", DAY,
                                       lock=False)
            out = {"ledger_lines": stock.ledger_lines(ctx, [move], srnb=True)}
            fields = ("ledger_lines[].debit", "ledger_lines[].credit")
        assert_money_fields(out, fields, currency)


def test_zero_cost_service_outputs(pg_engine, monkeypatch, currency, method):
    pg_engine = file_books(pg_engine)
    create_all(pg_engine)
    _case = books_case(currency, method)
    create_company(pg_engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    install(monkeypatch, pg_engine, consumer())
    books = Books(pg_engine, _case)
    empty = books.call("stock_on_hand", {"item": "@item:wire"}, write=False)
    assert_money_fields(empty, SERVICE_MONEY["stock_on_hand"], currency)
    seed(books, qty="1", rate="1" if currency == "JPY" else "0.001")
    inp = {"voucher_type": "sales_invoice", "voucher": "@v:zero", "posting_date": DAY.isoformat(),
           "lines": [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "0.125"}]}
    for op in ("preview_issue", "issue"):
        out = books.call(op, inp, write=op == "issue")
        assert_money_fields(out, ("lines[].cost",), currency)
        assert out["ledger_lines"] == []
        assert out["lines"][0]["card_note"] == f"less than {'1' if currency == 'JPY' else '0.001'} {currency}"


@pytest.mark.parametrize("kind,direction", [("opening", "in"), ("count", "in"), ("count", "out"), ("write_off", "out")])
def test_entry_posting_money_outputs(currency, kind, direction):
    value = Decimal("53" if currency == "JPY" else "53.125")
    pair = stock.Pair({"item_id": "item"}, {"id": "warehouse"}, "inventory", None, Decimal(10), value)
    move = stock.Move(pair, direction, Decimal(2), value, 1)
    role = {"opening": "opening_balance", "count": "stock_adjustment", "write_off": "stock_write_off"}[kind]
    out = {"lines": entry_posting_lines(kind, [move], currency, {role: "counter"})}
    assert_money_fields(out, ("lines[].debit", "lines[].credit"), currency)
    assert sum(Decimal(row["debit"]) for row in out["lines"]) == value


def assert_card(card, currency):
    check_card_amounts(card)
    assert card["currency"] == currency
    assert card["amounts"], "The scenario must actually show money"
    errors = []
    for amount in card["amounts"]:
        assert amount["currency"] == currency
        assert amount["kind"] in {"amount", "unit_price"}
        if amount["kind"] == "amount":
            errors += money_errors(amount, "value", currency, f"card.{amount['label']}")
        else:
            assert Decimal(amount["value"]) == Decimal("4.25")
    assert not errors, "\n".join(errors)


def run_contract(books, name, inp, currency, expected):
    contract = REGISTRY.contracts[name]
    proposed = approvals.propose(books.engine, contract, inp, company_id=books.company)
    assert proposed.status == "card", proposed
    assert_card(proposed.card, currency)
    out = approvals.approve(books.engine, proposed.approval_id, proposed.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    assert len(out.amounts) == len(expected)
    assert_money_fields({"amounts": out.amounts}, ("amounts[].value",), currency)
    assert [a["value"] for a in out.amounts] == expected
    assert all(a.get("kind", "amount") == "amount" and a["what"] == "value" for a in out.amounts)
    assert all(f"{a['value']} {currency}" in out.text for a in out.amounts)
    with books.engine.begin() as conn:
        replay = contract.find_by_operation_key(books.ctx(conn), proposed.operation_key)
    assert replay is not None
    assert [asdict(a) for a in replay.amounts] == [{**a, "kind": a.get("kind", "amount")} for a in out.amounts]
    assert replay.text == out.text and replay.figures == out.figures
    return out


def test_voucher_previews_results_and_replays(pg_engine, currency, method):
    books = Books(pg_engine, books_case(currency, method))
    line = {"item": "Wire", "warehouse": "Main Store", "quantity": "12.5", "rate": "4.25"}
    total = "53" if currency == "JPY" else "53.125"
    run_contract(books, "record_opening_stock", {"lines": [line]}, currency, [total])
    cost = "11" if currency == "JPY" else "10.625"
    off = run_contract(books, "write_off_stock", {"item": "Wire", "warehouse": "Main Store", "quantity": "2.5",
                                               "date": DAY.isoformat()}, currency, [cost])
    run_contract(books, "cancel_stock_movement", {"document": off.data["number"], "date": DAY.isoformat()}, currency, [cost])
    # A gain and a loss on different items exercise both count result amounts.
    with pg_engine.begin() as conn:
        ctx = books.ctx(conn)
        other = new_id()
        conn.execute(m.item.insert().values(id=other, company_id=books.company, name="Bolt", unit="unit", standard_rate="1"))
        stock.make_stock_item(ctx, other, method)
    run_contract(books, "record_stock_count", {"date": DAY.isoformat(), "lines": [
        {"item": "Wire", "warehouse": "Main Store", "counted": "10"},
        {"item": "Bolt", "warehouse": "Main Store", "counted": "2.5", "rate": "4.25"},
    ]}, currency, [cost, cost])
    with pg_engine.connect() as conn:
        assert stock.verify_stock(books.ctx(conn)) == []


class DeliveryInput(Input):
    supplier_id: str
    item_id: str
    warehouse_id: str
    settlement: str
    bank_account_id: str | None = None


def delivery_request(inp):
    return goods_received.GoodsReceived(inp.supplier_id,
        (goods_received.ReceiptLine(inp.item_id, "12.5", "4.25", inp.warehouse_id),),
        DAY, inp.settlement, inp.bank_account_id)


def install_delivery_contracts(monkeypatch):
    """Test-only registration; all backend authorization and ledger code stays real."""
    for name, module, model, request, suffix in (
        (goods_received.NAME, goods_received, DeliveryInput, delivery_request, "goods_received"),
    ):
        preview = getattr(module, "preview_" + suffix)
        commit = getattr(module, "commit_" + suffix)
        read_set = getattr(module, suffix + "_read_set")
        find = getattr(module, "find_" + suffix)
        contract = WriteContract(name, "stock", "write", "Exercise inactive delivery output formatting.", model,
            preview=lambda ctx, inp, fn=preview, req=request: fn(ctx, req(inp)),
            commit=lambda ctx, inp, key, fn=commit, req=request: fn(ctx, req(inp), key),
            read_set=lambda ctx, inp, fn=read_set, req=request: fn(ctx, req(inp)),
            find_by_operation_key=find, amounts=("value",), moves_money=True)
        # Registry.fill normally installs these frames while loading a plugin.
        # This test-only contract is added after load; issue the same real frame.
        contract.commit = approval_scope._wrap_contract(contract.commit, "stock", name, "commit")
        monkeypatch.setitem(REGISTRY.contracts, name, contract)
        monkeypatch.setitem(REGISTRY.contract_plugin, name, "stock")


@pytest.mark.parametrize("settlement", ["paid_now", "still_owed"])
def test_delivery_previews_results_and_replays(pg_engine, monkeypatch, currency, method, settlement):
    books = Books(pg_engine, books_case(currency, method))
    install_delivery_contracts(monkeypatch)
    with pg_engine.begin() as conn:
        ctx = books.ctx(conn)
        supplier = new_id()
        conn.execute(m.party.insert().values(id=supplier, company_id=books.company, kind="supplier", name="Supplier"))
        bank = ledger.account_by_number(ctx, "1100")["id"]
    total = "53" if currency == "JPY" else "53.125"
    out = run_contract(books, goods_received.NAME, {
        "supplier_id": supplier, "item_id": books.sym("@item:wire"), "warehouse_id": books.sym("@wh:main"),
        "settlement": settlement, "bank_account_id": bank if settlement == "paid_now" else None,
    }, currency, [total])
    run_contract(books, reverse_goods_received.NAME, {"delivery": out.data["number"], "date": DAY.isoformat()},
                 currency, [total])
    with pg_engine.connect() as conn:
        assert stock.verify_stock(books.ctx(conn)) == []


def test_setup_outputs_have_no_money(pg_engine, monkeypatch, currency):
    install(monkeypatch, pg_engine, setup_consumer())
    cases = [case for case in setup_cases() if case["books"]["currency"] == currency and "output" in case]
    assert cases
    # Cover all five setup operations in each currency using the existing cases.
    for operation in sorted(SETUP_SERVICES):
        case = next((case for case in cases if case["service"] == operation), None)
        if case is None:
            case = next(case for case in setup_cases() if case["service"] == operation and "output" in case)
            case = {**case, "books": {**case["books"], "currency": currency}}
        if IS_SQLITE_RUN:  # file books hold one company: start each case fresh
            pg_engine = empty_books()
            create_all(pg_engine)
            create_company(pg_engine, f"Stock fixture {case['name']}", case["books"]["currency"])
            install(monkeypatch, pg_engine, setup_consumer())
        books = SetupBooks(pg_engine, case)
        out = books.call_setup()
        assert out == books.resolve(case["output"])
        assert SERVICE_MONEY[operation] == ()

