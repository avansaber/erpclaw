"""Every pass-through field on every seam is refused with `stock_field_unsupported` (its field and, on a service
with lines, its 1-based line) before any read or any other refusal, and nothing is written; the same call without
the field works as before. The lot, the expiry, the unit, the expired-lot tick, the serial, the first serial, the
serial count and the reservation are read by stock, and a set scan is resolved before the service, so none of them
is a pass-through field any more."""
from __future__ import annotations

from datetime import date

import pytest

from erpclaw_core.common import Refusal
from erpclaw_stock import choose_warehouse, issue, preview_issue, preview_return, return_in
from erpclaw_stock import ChooseIn, IssueIn, ReturnIn
from erpclaw_stock.goods_in import (ReceiveInput, ReturnOutInput, preview_receive, preview_return_out, receive_in,
                                    return_out)
from erpclaw_stock.pass_through import FIELDS, refuse_unfilled

import goods_in_consumer as receiver
from service_plugins import install  # tests/ is on the path
from stock_fixtures import Books, consumer as stockuser
from test_goods_in_pair import DAY, case

FIRST = date(2026, 10, 1)
WORDS = {field: words for field, (_, words) in FIELDS.items()}


@pytest.fixture
def books(engine, monkeypatch):
    install(monkeypatch, engine, receiver.plugin(), stockuser())
    books = Books(engine, case(name="pass-through"))
    books.apply([{"op": "receive", "voucher": "@v:r", "item": "@item:wire", "warehouse": "@wh:main",
                  "qty": "10", "rate": "2.00", "date": FIRST.isoformat()}])
    books.apply([{"op": "issue", "voucher": "@v:s", "item": "@item:wire", "warehouse": "@wh:main",
                  "qty": "4", "date": DAY.isoformat(), "as": "sale1"}])
    return books


def chead(books):
    return {"item": books.sym("@item:wire"), "qty": "1"}


def ihead(books):
    return {"item": books.sym("@item:wire"), "warehouse": books.sym("@wh:main"), "qty": "1"}


def rhead(books):
    return {"voucher_type": "sales_invoice", "voucher": "inv-x", "posting_date": DAY}


def receive_line(books):
    return {"item": books.sym("@item:wire"), "warehouse": books.sym("@wh:main"), "qty": "1", "rate": "2.00"}


def receive_head(books):
    return {"voucher_type": receiver.RECEIPT_TYPE, "voucher": "rc-x", "posting_date": DAY}


def sendback_head(books):
    return {"voucher_type": receiver.SENDBACK_TYPE, "voucher": "sb-x", "posting_date": DAY,
            "original": {"voucher": books.sym("@v:r"), "line": 1}, "qty": "1"}


def return_head(books):
    return {"voucher_type": "sales_credit_note", "voucher": "cn-x", "posting_date": DAY,
            "original": {"voucher": books.sym("@v:s"), "line": 1}, "qty": "1"}


CASES = [
    # (service, input model, field, value, line or None)
    ("preview_receive", ReceiveInput, "bin", "B-1", 1),
    ("receive_in", ReceiveInput, "bin", "B-1", 1),
    ("preview_return_out", ReturnOutInput, "bin", "B-1", None),
    ("return_out", ReturnOutInput, "bin", "B-1", None),
]
WRAPPERS = {"preview_issue": preview_issue, "issue": issue, "preview_return": preview_return,
            "return_in": return_in, "choose_warehouse": choose_warehouse, "preview_receive": preview_receive,
            "receive_in": receive_in, "preview_return_out": preview_return_out, "return_out": return_out}


def build(books, service, model, field, value):
    if service in ("preview_issue", "issue"):
        return model(**{**rhead(books), "lines": [{**ihead(books), field: value}]})
    if service in ("preview_return", "return_in"):
        return model(**{**return_head(books), field: value})
    if service == "choose_warehouse":
        return model(**{**chead(books), field: value})
    if service in ("preview_receive", "receive_in"):
        return model(**{**receive_head(books), "lines": [{**receive_line(books), field: value}]})
    return model(**{**sendback_head(books), field: value})


@pytest.mark.parametrize("service,model,field,value,line", CASES,
                         ids=[f"{s}-{f}" for s, _, f, _, _ in CASES])
def test_each_field_on_each_seam_is_refused(books, service, model, field, value, line):
    inp = build(books, service, model, field, value)
    before = books.snapshot()
    with books.engine.connect() as conn:
        with pytest.raises(Refusal) as caught:
            WRAPPERS[service](books.ctx(conn), inp)
    assert caught.value.code == "stock_field_unsupported"
    assert caught.value.data == ({"field": field, "line": line} if line is not None else {"field": field})
    assert str(caught.value) == f"{WORDS[field]} on stock lines are not in ERPClaw yet."
    assert books.snapshot() == before  # nothing written


@pytest.mark.parametrize("service,model,line_builder", [
    ("preview_receive", ReceiveInput, receive_line),
    ("receive_in", ReceiveInput, receive_line),
])
def test_line_number_points_at_the_set_line(books, service, model, line_builder):
    head, field, value = receive_head(books), "bin", "B-1"
    inp = model(**{**head, "lines": [line_builder(books), {**line_builder(books), field: value}]})
    with books.engine.connect() as conn:
        with pytest.raises(Refusal) as caught:
            WRAPPERS[service](books.ctx(conn), inp)
    assert caught.value.code == "stock_field_unsupported"
    assert caught.value.data["line"] == 2


@pytest.mark.parametrize("service,model,raw", [
    ("preview_receive", ReceiveInput, {"item": "missing", "qty": "0", "rate": "2.00", "bin": "B-1"}),
    ("preview_return_out", ReturnOutInput, {"original": {"voucher": "missing", "line": 9}, "qty": "1",
                                            "bin": "B-1"}),
])
def test_field_refusal_runs_before_any_other_refusal(books, service, model, raw):
    if service in ("preview_receive",):
        inp = model(**{**receive_head(books), "lines": [raw]})
    elif service in ("preview_return_out", "preview_return"):
        head = sendback_head(books) if service == "preview_return_out" else return_head(books)
        head = {k: v for k, v in head.items() if k not in raw}
        inp = model(**{**head, **raw})
    else:
        inp = model(**raw)
    before = books.snapshot()
    with books.engine.connect() as conn:
        with pytest.raises(Refusal) as caught:
            WRAPPERS[service](books.ctx(conn), inp)
    assert caught.value.code == "stock_field_unsupported"
    assert books.snapshot() == before


def test_unset_fields_pass_and_the_calls_work(books):
    with books.engine.connect() as conn:
        ctx = books.ctx(conn)
        seen = preview_receive(ctx, ReceiveInput(**{**receive_head(books), "lines": [
            {**receive_line(books), "lot": "", "serial": None, "expiry": None}]}))
        assert seen["lines"][0]["value"] == "2.00"
        out = preview_issue(ctx, IssueIn(**{**rhead(books), "lines": [
            {**ihead(books), "lot": "", "serial": None, "use_expired_lot": False, "reservation": None}]}))
        assert out["lines"][0]["cost"] == "2.00"
        back = preview_return_out(ctx, ReturnOutInput(**sendback_head(books)))
        assert (back["cost"], back["receipt_cost"]) == ("2.00", "2.00")
        taken = preview_return(ctx, ReturnIn(**return_head(books)))
        assert taken["cost"] == "2.00"
        assert choose_warehouse(ctx, ChooseIn(**{**chead(books), "lot": ""}))["chosen"]["warehouse"] == \
            books.sym("@wh:main")


def test_refuse_unfilled_skips_allowed_unset_and_unknown_keys():
    refuse_unfilled({"bin": "B-1"}, {"bin"})
    refuse_unfilled({"lot": "", "serial": None, "expiry": None, "use_expired_lot": False}, ())
    refuse_unfilled({"qty": "1"}, ())
    refuse_unfilled({}, ())
    with pytest.raises(Refusal) as caught:
        refuse_unfilled({"bin": "B-1", "qty": "1"}, ())
    assert (caught.value.code, caught.value.data) == ("stock_field_unsupported", {"field": "bin"})
    with pytest.raises(Refusal) as caught:
        refuse_unfilled({"bin": "B-1"}, (), line=3)
    assert caught.value.data == {"field": "bin", "line": 3}


def test_lots_expiry_units_and_the_tick_are_read_not_refused():
    assert {"lot", "expiry", "unit", "use_expired_lot"}.isdisjoint(FIELDS)
    refuse_unfilled({"lot": "L-7", "expiry": "2027-01-01", "unit": "box", "use_expired_lot": True}, ())


def test_serials_are_read_not_refused():
    assert {"serial", "first_serial", "serial_count"}.isdisjoint(FIELDS)
    refuse_unfilled({"serial": "S-9", "first_serial": "S-100", "serial_count": "12"}, ())


def test_scans_are_read_not_refused():
    assert {"scan"}.isdisjoint(FIELDS)
    refuse_unfilled({"scan": "890123"}, ())


def test_reservations_are_read_not_refused():
    assert {"reservation"}.isdisjoint(FIELDS)
    refuse_unfilled({"reservation": "RSV-1"}, ())


READ_CASES = [
    # (service, input model, field, value): a serial on an item with no serial mark, read by stock and refused there
    ("preview_issue", IssueIn, "serial", "S-9"),
    ("preview_return", ReturnIn, "serial", "S-9"),
    ("choose_warehouse", ChooseIn, "serial", "S-9"),
    ("preview_receive", ReceiveInput, "serial", "S-9"),
    ("preview_receive", ReceiveInput, "first_serial", "S-100"),
    ("preview_receive", ReceiveInput, "serial_count", "12"),
    ("preview_return_out", ReturnOutInput, "serial", "S-9"),
]


@pytest.mark.parametrize("service,model,field,value", READ_CASES, ids=[f"{s}-{f}" for s, _, f, _ in READ_CASES])
def test_a_serial_field_reaches_stock_on_each_seam(books, service, model, field, value):
    inp = build(books, service, model, field, value)
    before = books.snapshot()
    with books.engine.connect() as conn:
        with pytest.raises(Refusal) as caught:
            WRAPPERS[service](books.ctx(conn), inp)
    assert caught.value.code == "serial_not_tracked"
    assert caught.value.data["serial"] == value
    assert books.snapshot() == before  # nothing written


SCAN_READ_CASES = [
    # (service, input model): an unknown scan on the pair, resolved before the service and refused there
    ("preview_receive", ReceiveInput),
    ("preview_return_out", ReturnOutInput),
]


@pytest.mark.parametrize("service,model", SCAN_READ_CASES, ids=[s for s, _ in SCAN_READ_CASES])
def test_a_scan_reaches_resolution_on_each_pair_seam(books, service, model):
    inp = build(books, service, model, "scan", "890123")
    before = books.snapshot()
    with books.engine.connect() as conn:
        with pytest.raises(Refusal) as caught:
            WRAPPERS[service](books.ctx(conn), inp)
    assert caught.value.code == "scan_unknown"
    assert caught.value.data == ({"field": "scan", "line": 1} if service == "preview_receive"
                                 else {"field": "scan"})
    assert books.snapshot() == before  # nothing written
