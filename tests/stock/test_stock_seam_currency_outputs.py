"""The money outputs of the five new seams in yen and Kuwaiti dinars: every money path at the books' scale,
with its currency, and the expected figures."""
from __future__ import annotations

from decimal import Decimal
import re

import pytest

from erpclaw_core.plugins import call_service

import goods_in_consumer as receiver
from service_plugins import install  # tests/ is on the path
from stock_fixtures import Books, consumer as stockuser
from test_goods_in_pair import DAY, case, receive, verify
from test_return_out import FIRST, add_supplier, goods_receipt, preview_sendback, sendback
from conftest import file_books

from erpclaw_core.db import create_all
from erpclaw_core.setup import create_company



SCALES = {"JPY": 0, "KWD": 3}
RECEIVE_VALUE = {"JPY": "53", "KWD": "53.125"}
RETURN_VALUE = {"JPY": "11", "KWD": "10.625"}
MONEY = {
    "preview_receive": ("lines[].value", "ledger_lines[].debit", "ledger_lines[].credit"),
    "receive_in": ("lines[].value", "ledger_lines[].debit", "ledger_lines[].credit"),
    "preview_return_out": ("cost", "receipt_cost", "ledger_lines[].debit", "ledger_lines[].credit"),
    "return_out": ("cost", "receipt_cost", "ledger_lines[].debit", "ledger_lines[].credit"),
    "goods_receipts": ("receipts[].total", "receipts[].lines[].value"),
}


@pytest.fixture(params=["JPY", "KWD"])
def currency(request):
    return request.param


@pytest.fixture(params=["moving_average", "fifo"])
def method(request):
    return request.param


@pytest.fixture
def books(engine, monkeypatch, currency, method):
    engine = file_books(engine)
    create_all(engine)
    _case = case(name="seam currency", currency=currency, method=method)
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    install(monkeypatch, engine, receiver.plugin(), stockuser())
    return Books(engine, _case)


def money_errors(row, field, currency, path):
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


def preview_receive_call(books, voucher="rc-1"):
    with books.engine.begin() as conn:
        return call_service(books.ctx(conn), receiver.NAME, "stock.preview_receive", books.resolve(
            {"voucher_type": receiver.RECEIPT_TYPE, "voucher": voucher, "posting_date": DAY.isoformat(),
             "lines": [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "12.5", "rate": "4.25"}]}))


def seed(books):
    books.apply([{"op": "receive", "voucher": "@v:seed", "item": "@item:wire", "warehouse": "@wh:main",
                  "qty": "12.5", "rate": "4.25", "date": FIRST.isoformat()}])


def test_preview_receive_money_outputs(books, currency):
    out = preview_receive_call(books)
    assert_money_fields(out, MONEY["preview_receive"], currency)
    assert out["lines"][0]["value"] == RECEIVE_VALUE[currency]


def test_receive_in_money_outputs(books, currency):
    out = receive(books, "rc-1", [{"item": "@item:wire", "warehouse": "@wh:main", "qty": "12.5",
                                   "rate": "4.25"}])
    assert_money_fields(out, MONEY["receive_in"], currency)
    assert out["lines"][0]["value"] == RECEIVE_VALUE[currency]
    verify(books)


def test_preview_return_out_money_outputs(books, currency):
    seed(books)
    out = preview_sendback(books, "sb-1", books.sym("@v:seed"), 1, "2.5")
    assert_money_fields(out, MONEY["preview_return_out"], currency)
    assert (out["cost"], out["receipt_cost"]) == (RETURN_VALUE[currency], RETURN_VALUE[currency])


def test_return_out_money_outputs(books, currency):
    seed(books)
    out = sendback(books, "sb-1", books.sym("@v:seed"), 1, "2.5")
    assert_money_fields(out, MONEY["return_out"], currency)
    assert (out["cost"], out["receipt_cost"]) == (RETURN_VALUE[currency], RETURN_VALUE[currency])
    verify(books)


def test_goods_receipts_money_outputs(books, currency):
    add_supplier(books)
    data = goods_receipt(books, "12.5", "4.25")
    with books.engine.begin() as conn:
        out = call_service(books.ctx(conn), receiver.NAME, "stock.goods_receipts",
                           {"number": data["number"]})
    assert out["receipts"][0]["total"] == RECEIVE_VALUE[currency]
    assert out["receipts"][0]["lines"][0]["value"] == RECEIVE_VALUE[currency]
    assert [row[field] for row, field in field_rows(out, "receipts[].total")]
    assert [row[field] for row, field in field_rows({"lines": out["receipts"][0]["lines"]}, "lines[].value")]
    errors = []
    for receipt in out["receipts"]:
        errors += money_errors(receipt, "total", currency, "receipts[].total")
        for line in receipt["lines"]:
            errors += money_errors({**line, "currency": receipt["currency"]}, "value", currency,
                                   "receipts[].lines[].value")
    assert not errors, "\n".join(errors)
    assert any(Decimal(v) == Decimal(RECEIVE_VALUE[currency])
               for v in [out["receipts"][0]["total"], out["receipts"][0]["lines"][0]["value"]])
    verify(books)
