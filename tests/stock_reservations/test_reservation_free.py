"""The free figure itself: the function, the read service from another plugin, and the stock list."""
from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.contracts import check_answer
from erpclaw_core.plugins import Plugin, call_service
from erpclaw_stock import reservations as rsv
from erpclaw_stock import stock_views as views
from service_plugins import install, manifest

from reservation_books import DAY, fresh, reserve, second_store


def _read(b, **fields):
    with b.engine.connect() as conn:
        out = views.list_stock(company_ctx(conn, company_id=b.company), views.ListStock(**fields))
    check_answer(views.LIST_STOCK, out)  # the amounts stand in the order of the text, as the door asks
    return out


def _caller(name: str, uses: list) -> Plugin:
    return Plugin(manifest=manifest(name, uses=list(uses)), kind="business-module", contracts=[],
                  artifact_digest="0" * 64)


def test_the_function_lists_each_warehouse_with_its_figures(engine):
    b = fresh(engine)
    second_store(b)
    b.receive("Widget", "Leeds", "30", "12.00", DAY)
    _, out = reserve(b, item="Widget", warehouse="Leeds", quantity="10", purpose="Job 12")
    assert out.status == "committed", out.text
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        found = rsv.free_quantity(ctx, b.ids["Widget"])
    assert [(r["warehouse_id"], str(r["on_hand"]), str(r["reserved"]), str(r["free"]))
            for r in found["warehouses"]] == [
        (b.ids["Main Warehouse"], "100", "0", "100"),
        (b.ids["Leeds"], "30", "10", "20")]
    assert [t for t, _ in found["read_set"]] == ["stock_head", "stock_head", "stock_reservation"]
    with b.engine.connect() as conn:
        one = rsv.free_quantity(company_ctx(conn, company_id=b.company),
                                b.ids["Widget"], b.ids["Leeds"])
    assert [(str(r["on_hand"]), str(r["reserved"]), str(r["free"])) for r in one["warehouses"]] == [
        ("30", "10", "20")]


def test_the_service_needs_a_stock_item_and_a_known_warehouse(engine):
    b = fresh(engine)
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        with pytest.raises(Refusal) as caught:
            rsv.free_quantity_fn(ctx, rsv.FreeQuantityIn(item="no-such-item"))
        assert caught.value.code == "not_stock_item"
        with pytest.raises(Refusal) as caught:
            rsv.free_quantity_fn(ctx, rsv.FreeQuantityIn(item=b.ids["Widget"],
                                                         warehouse="no-such-warehouse"))
        assert caught.value.code == "not_company_warehouse"


def test_the_service_answers_another_plugin(engine, monkeypatch):
    b = fresh(engine)
    _, out = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    assert out.status == "committed", out.text
    install(monkeypatch, engine, _caller("reservation_caller", ["stock.free_quantity?"]))
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        out = call_service(ctx, "reservation_caller", "stock.free_quantity",
                           {"item": b.ids["Widget"]})
    assert out["warehouses"] == [{"warehouse": b.ids["Main Warehouse"], "on_hand": "100",
                                  "reserved": "40", "free": "60"}]
    assert sorted(t for t, _ in out["read_set"]) == ["stock_head", "stock_reservation"]


def test_the_service_refuses_a_caller_that_declares_nothing(engine, monkeypatch):
    b = fresh(engine)
    install(monkeypatch, engine, _caller("quiet_caller", []))
    with b.engine.connect() as conn:
        with pytest.raises(Refusal) as caught:
            call_service(company_ctx(conn, company_id=b.company), "quiet_caller",
                         "stock.free_quantity", {"item": b.ids["Widget"]})
    assert caught.value.code == "undeclared_service"


def test_the_list_shows_reserved_and_free_in_two_warehouses(engine):
    b = fresh(engine)
    second_store(b)
    b.receive("Widget", "Leeds", "30", "12.00", DAY)
    _, first = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    _, second = reserve(b, item="Widget", warehouse="Leeds", quantity="30", purpose="Job 13")
    assert first.status == "committed" and second.status == "committed"
    held = _read(b, item="Widget")
    assert [(a.what, a.of, a.value) for a in held.amounts] == [
        ("on_hand", "Widget @ Main Warehouse", "100"),
        ("reserved", "Widget @ Main Warehouse", "40"),
        ("available", "Widget @ Main Warehouse", "60"),
        ("value", "Widget @ Main Warehouse", "1200.00"),
        ("on_hand", "Widget @ Leeds", "30"),
        ("reserved", "Widget @ Leeds", "30"),
        ("available", "Widget @ Leeds", "0"),
        ("value", "Widget @ Leeds", "360.00"),
        ("on_hand", "TOTAL", "130"),
        ("value", "TOTAL", "1560.00"),
        ("average_cost", "TOTAL", "12.00")]
    assert held.text.splitlines() == [
        "Widget @ Main Warehouse: 100 unit on hand, 40 reserved, 60 available, 1,200.00 USD",
        "Widget @ Leeds: 30 unit on hand, 30 reserved, 0 available, 360.00 USD",
        "TOTAL: 130 unit on hand, 1,560.00 USD. Cost of one on average: 12.00"]


def test_free_never_drops_below_zero(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="60", purpose="Job 12")
    assert made.status == "committed", made.text
    _, sold = b.run("write_off_stock", item="Widget", quantity="70", reason="water damage")
    assert sold.status == "committed", sold.text
    with b.engine.connect() as conn:
        found = rsv.free_quantity(company_ctx(conn, company_id=b.company), b.ids["Widget"])
    assert [(str(r["on_hand"]), str(r["reserved"]), str(r["free"])) for r in found["warehouses"]] == [
        ("30", "60", "0")]
    assert [(a.what, a.value) for a in _read(b, item="Widget").amounts
            if a.of == "Widget @ Main Warehouse"] == [
        ("on_hand", "30"), ("reserved", "60"), ("available", "0"), ("value", "360.00")]
