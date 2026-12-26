"""Per-order and per-line figures: the row shape, part delivery and part invoice, a cancelled invoice billing
nothing, and the amounts in the text's order."""
from __future__ import annotations

from datetime import date

import pytest

from erpclaw_core import contracts
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_sales.order_list import LIST_CONTRACT, ListSalesOrders

from order_books import deliver, invoice, order, stocked

RUN = LIST_CONTRACT.run


def _read(b, day: date | None = None, **fields):
    with b.engine.connect() as conn:
        return RUN(company_ctx(conn, company_id=b.company, business_date=day), ListSalesOrders(**fields))


def _per_contract_names(contract, amounts) -> None:
    """The amount-name rule with each contract declaring its own names: a name the contract does not declare is
    refused."""
    if any(a.what not in contract.amounts for a in amounts):
        raise Refusal("That answer named an amount it does not declare; nothing was shown.", "amount_name")


def _answer(out, monkeypatch) -> list[dict]:
    """The read answer as the door builds it: amounts named as the contract declares, each in the text, in order."""
    monkeypatch.setattr(contracts, "check_amount_names", _per_contract_names)
    real_shown = contracts._shown

    def _with_quantity(kind, value, currency):
        if kind == "quantity":
            try:
                contracts.to_decimal(value)
            except ValueError:
                return None
            return value
        return real_shown(kind, value, currency)

    monkeypatch.setattr(contracts, "_shown", _with_quantity)
    return contracts.check_answer(LIST_CONTRACT, out)


def test_row_shape_of_a_fresh_order(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    number = order(b, qty=6, delivery="2026-11-20")
    out = _read(b)
    assert out.data["rows"] == [{
        "number": number, "customer": "Hooli", "status": "submitted", "revision": 1,
        "delivery_date": "2026-11-20", "total": "168.00", "net": "168.00", "discount": "0.00",
        "import_ref": None,
        "lines": [{"line": 1, "item": "Copper Wire", "ordered": "6", "delivered": "0", "invoiced": "0",
                   "due": "6", "pre_move": "0"}]}], out.text
    assert f"line 1 Copper Wire: ordered 6, delivered 0, invoiced 0, due 6" in out.text, out.text
    assert [(a.what, a.of, a.value) for a in out.amounts] == [
        ("total", number, "168.00"), ("ordered", f"{number} line 1", "6"),
        ("delivered", f"{number} line 1", "0"), ("invoiced", f"{number} line 1", "0"),
        ("due", f"{number} line 1", "6")], out.text
    assert all(a.kind == "quantity" for a in out.amounts[1:]), out.text


def test_figures_after_part_delivery_and_part_invoice(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    number = order(b, qty=10, delivery="2026-11-18")
    deliver(b, number, 4)
    invoice(b, "Hooli", number)
    out = _read(b)
    (row,) = out.data["rows"]
    assert row["status"] == "partly_delivered", out.text
    assert row["total"] == "280.00" and row["net"] == "280.00", out.text
    assert row["lines"] == [{"line": 1, "item": "Copper Wire", "ordered": "10", "delivered": "4",
                             "invoiced": "4", "due": "6", "pre_move": "0"}], out.text
    assert "line 1 Copper Wire: ordered 10, delivered 4, invoiced 4, due 6" in out.text, out.text


def test_cancelled_invoice_bills_nothing(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    number = order(b, qty=10, delivery="2026-11-18")
    deliver(b, number, 4)
    first = invoice(b, "Hooli", number)
    _, out = b.run("cancel_invoice", invoice=first)
    assert out.status == "committed", out.text
    found = _read(b)
    (row,) = found.data["rows"]
    assert row["status"] == "partly_delivered", found.text
    assert row["lines"][0]["invoiced"] == "0", found.text
    assert row["lines"][0]["delivered"] == "4", found.text
    assert row["lines"][0]["due"] == "6", found.text


def test_amounts_follow_the_text_order(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    first = order(b, qty=6, delivery="2026-11-20")
    second = order(b, qty=70, delivery="2026-11-21")
    deliver(b, second, 60)
    out = _read(b)
    assert [a.of for a in out.amounts] == [
        first, f"{first} line 1", f"{first} line 1", f"{first} line 1", f"{first} line 1",
        second, f"{second} line 1", f"{second} line 1", f"{second} line 1", f"{second} line 1"], out.text
    got = _answer(out, monkeypatch)
    assert [(a["what"], a["of"], a["value"]) for a in got] == [
        ("total", first, "168.00"), ("ordered", f"{first} line 1", "6"),
        ("delivered", f"{first} line 1", "0"), ("invoiced", f"{first} line 1", "0"),
        ("due", f"{first} line 1", "6"), ("total", second, "1960.00"),
        ("ordered", f"{second} line 1", "70"), ("delivered", f"{second} line 1", "60"),
        ("invoiced", f"{second} line 1", "0"), ("due", f"{second} line 1", "10")], out.text
    assert "1,960.00" in out.text, out.text


def test_quantities_never_show_at_the_money_scale(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    order(b, qty=6, delivery="2026-11-20")
    out = _read(b)
    line = [ln for ln in out.text.splitlines() if ln.strip().startswith("line 1 ")][0]
    assert line.strip() == "line 1 Copper Wire: ordered 6, delivered 0, invoiced 0, due 6", out.text


def test_a_sales_order_is_found_by_the_number_it_had_in_earlier_books(engine, monkeypatch):
    from decimal import Decimal

    from erpclaw_core.masters import find_customer, find_item
    from erpclaw_sales import service, stock_sales as ss

    b = stocked(engine, monkeypatch)

    def brought(ctx, old: str | None) -> str:
        """An order made as the move-in makes it: the old number is stored once, with the order."""
        lines = [(find_item(ctx, "Copper Wire"), Decimal(1))]
        priced, total = service.price_lines(ctx, lines)
        return ss.create_order(ctx, find_customer(ctx, "Hooli"), priced, total, ctx.today, None,
                               import_ref=old)["number"]

    with b.engine.begin() as conn:
        first = brought(b.ctx(conn), "A-1042")
        second = brought(b.ctx(conn), None)
    with engine.connect() as conn:
        ctx = b.ctx(conn)
        assert ss.find_order(ctx, " a-1042 ")["number"] == first
        assert ss.find_order(ctx, second)["number"] == second
    with b.engine.begin() as conn:
        third = brought(b.ctx(conn), "A-1042")
    with engine.connect() as conn:
        with pytest.raises(Refusal) as two:
            ss.find_order(b.ctx(conn), "A-1042")
    assert two.value.code == "order_unknown" and "has the old number 'A-1042'" in two.value.message
    assert {c["ref"]["order"] for c in two.value.data["choices"]} == {first, third}
