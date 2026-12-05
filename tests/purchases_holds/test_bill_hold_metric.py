"""The payables figure counts supplier credits: a credit lowers the supplier's row, and a credit above the bill
leaves the supplier's row in their favour. Without any credit the figure and its basis read as before.
"""
from __future__ import annotations

from erpclaw_core import door

from credit_plant import planted_credit
from hold_helpers import SUPPLIER, bill, dated, run, supplier

BASIS = "opening supplier items and deliveries less supplier payments"


def read(engine, fields):
    out = door.act(engine, "get_metric", fields, door.person(engine))
    assert out["kind"] == "read", out
    return out


def test_the_figure_without_a_credit_reads_as_before(engine, dated):
    supplier(engine)
    bill(engine, "300.00")
    out = read(engine, {"metric": "payables"})
    assert out["data"]["value"] == "300.00"
    assert out["data"]["rows"] == [{"name": SUPPLIER, "value": "300.00"}]
    assert f"Basis: {BASIS}." in out["text"]


def test_a_credit_lowers_the_suppliers_row(engine, dated, planted_credit):
    supplier(engine)
    number = bill(engine, "300.00")
    out = run(engine, "plant_supplier_credit", {"bill": number, "amount": "60.00"})
    assert out.status == "committed", (out.status, out.text)
    out = read(engine, {"metric": "payables"})
    assert out["data"]["value"] == "240.00"
    assert out["data"]["rows"] == [{"name": SUPPLIER, "value": "240.00"}]
    assert f"Basis: {BASIS} and supplier credits." in out["text"]


def test_a_credit_above_the_bill_leaves_the_row_in_the_suppliers_favour(engine, dated, planted_credit):
    supplier(engine)
    number = bill(engine, "300.00")
    out = run(engine, "plant_supplier_credit",
              {"bill": number, "amount": "300.00", "credit_total": "400.00"})
    assert out.status == "committed", (out.status, out.text)
    out = read(engine, {"metric": "payables"})
    assert out["data"]["value"] == "-100.00"
    assert out["data"]["rows"] == [{"name": SUPPLIER, "value": "-100.00"}]
    assert "(credit in their favour)" in out["text"]
