"""Items, near names and the supplier payment are ready for the model."""
import json
import sys

import pytest
from sqlalchemy import select

sys.path.insert(0, "tests")
from bookdiff import changes, snapshot

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core import masters
from erpclaw_core.plugins import REGISTRY


def propose(engine, name, fields):
    return approvals.propose(engine, REGISTRY.contracts[name], fields)


def approve(engine, card):
    return approvals.approve(engine, card.approval_id, card.digest)


def filled_map(card):
    return {e["field"]: e for e in card.get("filled_in", [])}


def test_add_item_minimal_lists_unit_and_kind(engine):
    before = snapshot(engine)
    card = propose(engine, "add_item", {"name": "Widgets", "price": "25.00"})
    assert card.status == "card", (card.status, card.text)
    got = filled_map(card.card)
    assert set(got) == {"unit", "kind"}, got
    assert got["unit"]["value"] == "each" and got["unit"]["why"] == "standard"
    assert got["kind"]["value"] == "service" and got["kind"]["why"] == "standard"
    for e in got.values():
        assert isinstance(e["text"], str) and e["text"].count(".") == 1, e
    diff = changes(before, snapshot(engine))
    assert set(diff) == {"approval"}, diff
    out = approve(engine, card)
    assert out.status == "committed", (out.status, out.text)
    with engine.connect() as conn:
        row = conn.execute(select(m.item).where(m.item.c.name == "Widgets")).mappings().one()
        assert (row["unit"], row["kind"]) == ("each", "service")
        assert str(row["standard_rate"]) == "25.00"


def test_add_item_stock_without_method_refused_with_two_choices(engine):
    with pytest.raises(Refusal) as e:
        propose(engine, "add_item", {"name": "Steel Beam", "price": "100.00", "kind": "stock"})
    assert e.value.code == "valuation_method_missing"
    assert e.value.data.get("field") == "valuation_method"
    labels = [c["label"] for c in e.value.data.get("choices", [])]
    assert labels == ["FIFO", "Moving average"]
    assert e.value.options == ["FIFO", "Moving average"]


def test_add_item_stock_with_one_warehouse_lists_warehouse(engine):
    before = snapshot(engine)
    first = propose(engine, "add_item", {"name": "Steel Beam", "price": "100.00",
                                        "kind": "stock", "valuation_method": "fifo"})
    assert first.status == "card", (first.status, first.text)
    got = filled_map(first.card)
    assert got["warehouse"]["value"] == "Main Warehouse", got
    assert got["warehouse"]["why"] == "only_one"
    assert got["unit"]["value"] == "each"
    assert "kind" not in got
    diff = changes(before, snapshot(engine))
    assert set(diff) == {"approval"}, diff
    assert approve(engine, first).status == "committed"
    before = snapshot(engine)
    second = propose(engine, "add_item", {"name": "Iron Rod", "price": "50.00",
                                         "kind": "stock", "valuation_method": "fifo"})
    assert second.status == "card", (second.status, second.text)
    got = filled_map(second.card)
    assert got["warehouse"]["value"] == "Main Warehouse", got
    assert got["warehouse"]["why"] == "only_one"
    diff = changes(before, snapshot(engine))
    assert set(diff) == {"approval"}, diff
    assert approve(engine, second).status == "committed"


def test_add_item_no_price_refused(engine):
    with pytest.raises(Refusal) as e:
        propose(engine, "add_item", {"name": "Freebie"})
    assert e.value.code == "item_price_missing"
    assert e.value.data.get("field") == "price"
    assert not e.value.data.get("choices")


def test_near_name_add_customer_warns_and_flag_false_refuses(engine):
    with pytest.raises(Refusal) as e:
        propose(engine, "add_customer", {"name": "Hooli Labs", "email": "ap@hooli-labs.example",
                                        "new_customer": False})
    assert e.value.code == "customer_exists"
    before = snapshot(engine)
    card = propose(engine, "add_customer", {"name": "Hooli Labs", "email": "ap@hooli-labs.example"})
    assert card.status == "card", (card.status, card.text)
    assert any("Hooli is already a customer" in w for w in card.card["warnings"]), card.card["warnings"]
    assert filled_map(card.card) == {}
    diff = changes(before, snapshot(engine))
    assert set(diff) == {"approval"}, diff
    out = approve(engine, card)
    assert out.status == "committed", (out.status, out.text)


def test_near_name_add_supplier_warns_and_flag_false_refuses(engine):
    with engine.begin() as conn:
        masters.create_party(company_ctx(conn), "supplier", "Hooli")
    with pytest.raises(Refusal) as e:
        propose(engine, "add_supplier", {"name": "Hooli Labs", "new_supplier": False})
    assert e.value.code == "supplier_exists"
    before = snapshot(engine)
    card = propose(engine, "add_supplier", {"name": "Hooli Labs"})
    assert card.status == "card", (card.status, card.text)
    assert any("Hooli is already a supplier" in w for w in card.card["warnings"]), card.card["warnings"]
    diff = changes(before, snapshot(engine))
    assert set(diff) == {"approval"}, diff
    assert approve(engine, card).status == "committed"


def test_near_name_add_item_warns_and_flag_false_refuses(engine):
    with pytest.raises(Refusal) as e:
        propose(engine, "add_item", {"name": "Copper Line", "price": "10.00", "new_item": False})
    assert e.value.code == "item_exists"
    before = snapshot(engine)
    card = propose(engine, "add_item", {"name": "Copper Line", "price": "10.00"})
    assert card.status == "card", (card.status, card.text)
    assert any("Copper Wire is already an item" in w for w in card.card["warnings"]), card.card["warnings"]
    got = filled_map(card.card)
    assert set(got) == {"unit", "kind"}, got
    diff = changes(before, snapshot(engine))
    assert set(diff) == {"approval"}, diff
    assert approve(engine, card).status == "committed"


def test_near_name_change_customer_warns_and_flag_false_refuses(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        masters.create_party(ctx, "customer", "Copperline Metals")
        masters.create_party(ctx, "customer", "Lakeside Parts")
    with pytest.raises(Refusal) as e:
        propose(engine, "change_customer", {"customer": "Copperline Metals", "name": "Lakeside Part",
                                           "new_customer": False})
    assert e.value.code == "customer_exists"
    before = snapshot(engine)
    card = propose(engine, "change_customer", {"customer": "Copperline Metals", "name": "Lakeside Part"})
    assert card.status == "card", (card.status, card.text)
    assert any("Lakeside Parts is already a customer" in w for w in card.card["warnings"]), card.card["warnings"]
    diff = changes(before, snapshot(engine))
    assert set(diff) == {"approval"}, diff
    assert approve(engine, card).status == "committed"


def _owe_supplier(engine, name="Supplier X", amount="1200.00"):
    with engine.begin() as conn:
        masters.create_party(company_ctx(conn), "supplier", name)
    card = propose(engine, "record_opening_position", {
        "supplier_lines": [{"supplier": name, "amount": amount}]})
    assert card.status == "card", (card.status, card.text)
    out = approve(engine, card)
    assert out.status == "committed", (out.status, out.text)


def test_pay_supplier_defaults_date_and_account_and_posts(engine):
    _owe_supplier(engine)
    with engine.connect() as conn:
        today = company_ctx(conn).today.isoformat()
    before = snapshot(engine)
    card = propose(engine, "pay_supplier", {"supplier": "Supplier X", "amount": "500.00"})
    assert card.status == "card", (card.status, card.text)
    got = filled_map(card.card)
    assert set(got) == {"date", "pay_from"}, got
    assert got["date"]["value"] == today and got["date"]["why"] == "today"
    assert got["pay_from"]["value"] == "1100 Bank" and got["pay_from"]["why"] == "only_one"
    for e in got.values():
        assert isinstance(e["text"], str) and e["text"].count(".") == 1, e
    diff = changes(before, snapshot(engine))
    assert set(diff) == {"approval"}, diff
    out = approve(engine, card)
    assert out.status == "committed", (out.status, out.text)
    assert out.data["number"].startswith("SPAY-")
    with engine.connect() as conn:
        rows = conn.execute(select(m.ledger_entry).join(
            m.posting, m.posting.c.id == m.ledger_entry.c.posting_id).where(
            m.posting.c.voucher_type == "supplier_payment")).mappings().all()
        assert len(rows) == 2


def test_pay_supplier_two_accounts_ambiguous(engine):
    _owe_supplier(engine)
    cash = propose(engine, "add_cash_account", {})
    assert cash.status == "card", (cash.status, cash.text)
    assert approve(engine, cash).status == "committed"
    with pytest.raises(Refusal) as e:
        propose(engine, "pay_supplier", {"supplier": "Supplier X", "amount": "100.00"})
    assert e.value.code == "account_ambiguous"
    assert e.value.data.get("field") == "pay_from"
    labels = sorted(c["label"] for c in e.value.data.get("choices", []))
    assert labels == ["1100 Bank", "1110 Cash on Hand"], labels
    assert sorted(e.value.options) == labels


def test_reverse_supplier_payment_defaults_date(engine):
    _owe_supplier(engine)
    paid = propose(engine, "pay_supplier", {"supplier": "Supplier X", "amount": "200.00",
                                           "date": "2026-10-26", "pay_from": "1100 Bank"})
    assert paid.status == "card", (paid.status, paid.text)
    assert filled_map(paid.card) == {}
    out = approve(engine, paid)
    assert out.status == "committed", (out.status, out.text)
    number = out.data["number"]
    with engine.connect() as conn:
        today = company_ctx(conn).today.isoformat()
    before = snapshot(engine)
    card = propose(engine, "reverse_supplier_payment", {"payment": number})
    assert card.status == "card", (card.status, card.text)
    got = filled_map(card.card)
    assert set(got) == {"date"}, got
    assert got["date"]["value"] == today and got["date"]["why"] == "today"
    diff = changes(before, snapshot(engine))
    assert set(diff) == {"approval"}, diff
    assert approve(engine, card).status == "committed"


def test_pay_supplier_amount_accepts_text_and_int_refuses_float():
    from pydantic import ValidationError

    from erpclaw_core.core_contracts import PaySupplierInput

    assert PaySupplierInput(supplier="S", amount="100.00").amount is not None
    assert PaySupplierInput(supplier="S", amount=100).amount is not None
    with pytest.raises(ValidationError):
        PaySupplierInput(supplier="S", amount=1.5)
    with pytest.raises(ValidationError):
        PaySupplierInput(supplier="S", amount=True)


def test_tool_schema_shows_step_b_fields():
    schemas = {n: REGISTRY.contracts[n].tool_schema()["function"]["parameters"] for n in (
        "add_customer", "add_supplier", "add_item", "change_customer", "change_supplier",
        "change_item", "pay_supplier", "reverse_supplier_payment")}
    assert set(schemas["add_customer"]["properties"]) >= {"name", "email", "city", "new_customer"}
    assert set(schemas["add_supplier"]["properties"]) >= {"name", "email", "city", "new_supplier"}
    item_props = schemas["add_item"]["properties"]
    assert set(item_props) >= {"name", "price", "unit", "kind", "valuation_method",
                              "warehouse", "inventory_account", "new_item"}
    assert item_props["price"]["type"] == "string"
    assert "price" not in schemas["add_item"].get("required", [])
    assert set(schemas["change_customer"]["properties"]) >= {"customer", "name", "new_customer"}
    assert set(schemas["change_supplier"]["properties"]) >= {"supplier", "name", "new_supplier"}
    assert set(schemas["change_item"]["properties"]) >= {"item", "name", "new_item"}
    pay_props = schemas["pay_supplier"]["properties"]
    assert set(pay_props) >= {"supplier", "amount", "date", "pay_from"}
    assert pay_props["amount"]["type"] == "string"
    assert set(schemas["reverse_supplier_payment"]["properties"]) >= {"payment", "date", "reason"}
    for props in schemas.values():
        for name, spec in props["properties"].items():
            assert "owner" not in spec.get("description", "").lower(), (name, spec)
