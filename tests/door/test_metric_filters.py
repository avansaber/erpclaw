"""get_metric receivables takes its own customer and city filters, and every filter a figure does not take
is refused.

`receivables` with `customer` or `city` answered "Filtering by customer or city is not
in ERPClaw yet." before it ran the figure, although the figure filters by both. Also `customer` and `city` with `stock_on_hand`, and `supplier` with any figure other than
`payables`, were ignored without a word, so an unfiltered figure read as a filtered one. Which filters a figure
takes is read from the registry; the refusal names the figures that take the filter.

The demo books (Stark Manufacturing, today 26 Oct 2026) owe: Wayne Enterprises 1,340.00 (1,800.00 + 540.00 less
1,000.00 paid), Pied Piper 3,170.00, Initech 360.00 (its 56.00 draft is not owed); Acme Corporation and Hooli owe
nothing. Acme Corporation and Initech are in Pune.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.core_contracts import _metrics_taking
from erpclaw_stock import service as stock


def _read(engine, fields):
    read = door.act(engine, "get_metric", fields, door.person(engine))
    assert read["kind"] == "read", read
    return read


def _refused(engine, fields, field):
    refused = door.act(engine, "get_metric", fields, door.person(engine))
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "metric_filter_not_supported", refused
    assert refused["field"] == field, refused
    for name in _metrics_taking(field):  # the figures that take the filter, read from the registry
        assert name in refused["text"], refused["text"]
    assert fields["metric"] not in _metrics_taking(field)
    return refused


def test_receivables_for_one_customer_is_that_customers_figure(engine):
    read = _read(engine, {"metric": "receivables", "customer": "Wayne Enterprises"})
    assert "not in ERPClaw yet" not in read["text"]
    assert read["data"]["value"] == "1340.00"
    assert read["data"]["rows"] == [{"name": "Wayne Enterprises", "value": "1340.00"}]
    assert read["text"].startswith("Owed to us (Wayne Enterprises) as of 26 Oct 2026: 1,340.00 USD"), read["text"]
    assert {"what": "value", "of": None, "value": "1340.00", "currency": "USD"} in read["amounts"]


def test_receivables_for_a_city_is_that_citys_figure(engine):
    read = _read(engine, {"metric": "receivables", "city": "Pune"})
    assert "not in ERPClaw yet" not in read["text"]
    assert read["data"]["value"] == "360.00"
    assert read["data"]["rows"] == [{"name": "Initech", "value": "360.00"}]
    assert read["text"].startswith("Owed to us (customers in Pune) as of 26 Oct 2026: 360.00 USD"), read["text"]


def test_receivables_for_a_customer_who_owes_nothing_says_zero(engine):
    read = _read(engine, {"metric": "receivables", "customer": "Acme Corporation"})
    assert read["data"]["value"] == "0.00"
    assert read["data"]["rows"] == []
    assert read["text"].startswith("Owed to us (Acme Corporation) as of 26 Oct 2026: 0.00 USD"), read["text"]


def test_receivables_without_a_filter_is_unchanged(engine):
    read = _read(engine, {"metric": "receivables"})
    assert read["data"]["value"] == "4870.00"
    assert [r["name"] for r in read["data"]["rows"]] == ["Pied Piper", "Wayne Enterprises", "Initech"]


def test_receivables_for_an_unknown_customer_is_not_the_whole_figure(engine):
    answer = door.act(engine, "get_metric", {"metric": "receivables", "customer": "Nobody Such Ltd"},
                      door.person(engine))
    assert answer["kind"] == "refusal", answer
    assert answer.get("data", {}).get("value") != "4870.00"


def _stock_item(engine) -> None:
    """Widget, a stock item, and the Main Warehouse: the stock_on_hand figure runs for Widget."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Warehouse", None, default=True)
        iid = new_id()
        conn.execute(m.item.insert().values(id=iid, company_id=ctx.company_id, name="Widget",
                                            unit="unit", standard_rate="15.00"))
        stock.make_stock_item(ctx, iid, "moving_average", None)


def test_stock_on_hand_with_customer_is_refused(engine):
    _stock_item(engine)
    assert _read(engine, {"metric": "stock_on_hand", "item": "Widget"})["text"].startswith("Stock on hand")
    refused = _refused(engine, {"metric": "stock_on_hand", "item": "Widget", "customer": "Acme Corporation"},
                       "customer")
    assert "receivables" in refused["text"]


def test_stock_on_hand_with_city_is_refused(engine):
    _stock_item(engine)
    refused = _refused(engine, {"metric": "stock_on_hand", "item": "Widget", "city": "Pune"}, "city")
    assert "receivables" in refused["text"]


def test_receivables_with_supplier_is_refused_and_names_payables(engine):
    refused = _refused(engine, {"metric": "receivables", "supplier": "Steel Co"}, "supplier")
    assert refused["text"] == "The supplier filter is only for the payables figure."


def test_sales_with_supplier_is_refused(engine):
    _refused(engine, {"metric": "sales", "supplier": "Steel Co"}, "supplier")


def test_unpaid_bill_count_with_supplier_is_refused(engine):
    _refused(engine, {"metric": "unpaid_bill_count", "supplier": "Steel Co"}, "supplier")


def test_payables_with_customer_is_refused_not_labelled_as_filtered(engine):
    refused = _refused(engine, {"metric": "payables", "customer": "Acme Corporation"}, "customer")
    assert "Owed by us" not in refused["text"]


def test_payables_with_supplier_still_runs(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        conn.execute(m.party.insert().values(id=new_id(), company_id=cid, kind="supplier", name="Steel Co"))
    read = _read(engine, {"metric": "payables", "supplier": "Steel Co"})
    assert read["text"].startswith("Owed by us (Steel Co)"), read["text"]


def test_unknown_measure_with_customer_keeps_its_own_answer(engine):
    read = _read(engine, {"metric": "other", "customer": "Acme Corporation"})
    assert "doesn't track that measure" in read["text"]
