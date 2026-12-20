"""Supplier bills keep their approved figures across the app service boundary."""
import ast
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import ANY, patch

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url

from erpclaw_core import approvals, books_update, door, models, payables
from erpclaw_core.common import Refusal
from erpclaw_currency.tables import currency_rate
from erpclaw_core.money import MAX_INTEGER_DIGITS
from erpclaw_core.plugins import REGISTRY, disable_plugin, enable_plugin, is_enabled, uninstall_plugin
from erpclaw_plugin_kit import check_imports
from erpclaw_plugin_kit.target import Target
from erpclaw_purchases import PLUGIN, bill_tax, bills, submit
from test_bill_tax import _stored
from test_cancel_takeover import (
    BILL_DATE, SUPPLIER, _add_tax, _bill_row, _company, _open_payables, _receive, _setup,
)


@pytest.fixture
def owner(engine):
    with engine.begin() as conn:
        for app in ("purchases", "currency", "tax", "stock"):
            if not is_enabled(conn, app):
                enable_plugin(conn, app)
    _setup(engine, _company(engine))
    return door.person(engine)


def _fields(**extra):
    return {"supplier": SUPPLIER, "date": BILL_DATE,
            "lines": [{"account": "Electricity", "amount": "920.00"}], **extra}


def _approve(engine, owner, action, fields):
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    result = door.approve(engine, card["card_id"], card["digest"], owner)
    assert result["kind"] == "posted", result
    return card, result


def _watch(monkeypatch, name):
    calls = []
    service = REGISTRY.services[name]

    def record(ctx, inp):
        calls.append(inp.model_dump())
        return service.fn(ctx, inp)

    monkeypatch.setitem(REGISTRY.services, name, replace(service, fn=record))
    return calls


def _read_keys(engine, card, name):
    with engine.connect() as conn:
        read_set = conn.scalar(select(models.approval.c.read_set_json).where(
            models.approval.c.id == card["card_id"]))
    return {key for table, key, _ in json.loads(read_set) if table == name}


def _legs(posted):
    posting, = posted["ledger"]
    return [(line["name"], line["side"], line["amount"]) for line in posting["lines"]]


def _taxed():
    return [{"account": "Electricity", "amount": "920.00", "taxes": ["INPUT10"]}]


def test_stored_bill_tax_comes_from_the_tax_service(engine, owner, monkeypatch):
    """1. Submit from the stored base and tax, including after a rate change."""
    _add_tax(engine, owner)
    _, draft = _approve(engine, owner, "record_bill", _fields(lines=_taxed(), submit=False))
    number = draft["data"]["number"]
    bill_id = _bill_row(engine, _company(engine), number)["id"]
    _approve(engine, owner, "change_tax_rate", {"tax": "INPUT10", "rate": "12", "start": "2026-11-16"})
    rates = _watch(monkeypatch, "tax.rates_by_id")
    computes = _watch(monkeypatch, "tax.compute")
    with patch.object(submit, "call_service", wraps=submit.call_service) as reads:
        card, result = _approve(engine, owner, "submit_bill", {"bill": number})
    reads.assert_any_call(ANY, "purchases", "tax.stored_lines",
                          {"voucher_type": "supplier_bill", "voucher_id": bill_id})
    assert not computes
    assert any("INPUT10 on 920.00 = 92.00" == row["value"] for row in card["rows"])
    assert _legs(result) == [("Electricity", "debit", "920.00"), ("Tax payable — INPUT10", "debit", "92.00"),
                             ("Accounts Payable", "credit", "1012.00")]
    stored, _ = _stored(engine, bill_id)
    assert [(r["kind"], r["base"], r["amount"]) for r in stored] == [
        ("base", Decimal("920"), Decimal("920")), ("tax", Decimal("920"), Decimal("92"))]
    assert _read_keys(engine, card, "tax_line") == {r["id"] for r in stored}
    with engine.begin() as conn:
        disable_plugin(conn, "tax")
    refused = door.act(engine, "record_bill", _fields(lines=_taxed()), owner)
    assert refused["kind"] == "nothing_fits"
    with pytest.raises(Refusal) as caught:
        approvals.propose(engine, REGISTRY.contracts["record_bill"], _fields(lines=_taxed()))
    assert (caught.value.code, caught.value.capability, caught.value.message) == (
        "planned", "planned.tax", "Tax on bills is not switched on in these books.")
    _, plain = _approve(engine, owner, "record_bill", _fields(submit=False))
    _, result = _approve(engine, owner, "submit_bill", {"bill": plain["data"]["number"]})
    assert _legs(result) == [("Electricity", "debit", "920.00"), ("Accounts Payable", "credit", "920.00")]
    assert rates


def test_submit_bill_after_tax_uninstall_keeps_included_tax(engine, owner, runtime_login):
    """1. An unavailable tax history prevents approval of an incomplete posting."""
    _approve(engine, owner, "add_tax_rate", {
        "name": "Included", "kind": "purchase", "rate": "10", "price_included": True})
    _, draft = _approve(engine, owner, "record_bill", _fields(submit=False, lines=[
        {"account": "Electricity", "amount": "110.00", "taxes": ["Included"]}]))
    number = draft["data"]["number"]
    _, plain = _approve(engine, owner, "record_bill", _fields(submit=False, lines=[
        {"account": "Electricity", "amount": "110.00"}]))
    cid = _company(engine)
    bill_id = _bill_row(engine, cid, number)["id"]
    stored, _ = _stored(engine, bill_id)
    assert [(r["kind"], r["amount"]) for r in stored] == [("base", Decimal("100")), ("tax", Decimal("10"))]
    card = door.act(engine, "submit_bill", {"bill": number}, owner)
    assert card["kind"] == "card", card
    assert _read_keys(engine, card, "tax_line") == {r["id"] for r in stored}

    with engine.begin() as conn:
        uninstall_plugin(conn, "usa")
        uninstall_plugin(conn, "tax")
    refused = door.approve(engine, card["card_id"], card["digest"], owner)
    fresh_attempt = door.act(engine, "submit_bill", {"bill": number}, owner)
    for refusal in (refused, fresh_attempt):
        assert (refusal["kind"], refusal.get("code")) == ("refusal", "plugin_not_installed")
        assert "run erpclaw-books-update to restore the tax app" in refusal["text"]
        assert not refusal.get("next_action")
    assert _bill_row(engine, cid, number)["status"] == "draft"
    assert _open_payables(engine, cid) == []
    with engine.connect() as conn:
        assert conn.scalar(select(models.posting.c.id).where(
            models.posting.c.voucher_type == "supplier_bill", models.posting.c.voucher_id == bill_id)) is None

    _, posted = _approve(engine, owner, "submit_bill", {"bill": plain["data"]["number"]})
    assert _legs(posted) == [("Electricity", "debit", "110.00"), ("Accounts Payable", "credit", "110.00")]
    assert books_update.update(engine, make_url(runtime_login).username)["updated"]
    fresh, posted = _approve(engine, owner, "submit_bill", {"bill": number})
    assert _read_keys(engine, fresh, "tax_line") == {r["id"] for r in stored}
    assert _legs(posted) == [("Electricity", "debit", "100.00"), ("Tax payable — Included", "debit", "10.00"),
                             ("Accounts Payable", "credit", "110.00")]


def test_submit_plain_draft_saved_without_tax_installed(engine, owner):
    """1. A draft approved without tax can post while the tax app is uninstalled."""
    with engine.begin() as conn:
        uninstall_plugin(conn, "usa")
        uninstall_plugin(conn, "tax")
    _, draft = _approve(engine, owner, "record_bill", _fields(submit=False, lines=[
        {"account": "Electricity", "amount": "110.00"}]))
    card, posted = _approve(engine, owner, "submit_bill", {"bill": draft["data"]["number"]})
    assert not _read_keys(engine, card, "tax_line")
    assert _legs(posted) == [("Electricity", "debit", "110.00"), ("Accounts Payable", "credit", "110.00")]


def test_missing_tax_rate_offers_current_purchase_choices(engine, owner, monkeypatch):
    """1. An unavailable liability account uses today's purchase-side choices."""
    _add_tax(engine, owner)
    _approve(engine, owner, "add_tax_rate", {"name": "Dual", "kind": "both", "rate": "5"})
    _approve(engine, owner, "add_tax_rate", {"name": "Sales", "kind": "sale", "rate": "8"})
    _, draft = _approve(engine, owner, "record_bill", _fields(lines=_taxed(), submit=False))
    choices = _watch(monkeypatch, "tax.choices_on")
    call_service = bill_tax.call_service

    def missing_rate(ctx, caller, name, fields):
        if name == "tax.rates_by_id":
            fields = {"rate_ids": ["missing-rate"]}
        return call_service(ctx, caller, name, fields)

    monkeypatch.setattr(bill_tax, "call_service", missing_rate)
    out = door.act(engine, "record_bill", _fields(lines=_taxed()), owner)
    assert out.get("code") == "tax_unknown", out["kind"]
    assert out["field"] == "tax"
    assert out["choices"] == [{"label": name, "fields": {"tax": name}} for name in ["Dual", "INPUT10"]]
    assert choices and choices[-1]["side"] == "purchase"

    with engine.begin() as conn:
        disable_plugin(conn, "tax")
    number = draft["data"]["number"]
    out = door.act(engine, "submit_bill", {"bill": number}, owner)
    assert out.get("code") == "tax_unknown", out
    assert out["field"] == "tax" and not out.get("choices")
    assert _bill_row(engine, _company(engine), number)["status"] == "draft"


def test_a_bill_over_a_receipt_takes_over_once(engine, owner):
    """2. The receipt keeps its payable and the bill posts only its tax."""
    _add_tax(engine, owner)
    receipt = _receive(engine, owner)
    cid = _company(engine)
    item = _open_payables(engine, cid)[0]
    _, result = _approve(engine, owner, "record_bill", _fields(goods_received=receipt, lines=_taxed()))
    number = result["data"]["number"]
    assert _legs(result) == [("Tax payable — INPUT10", "debit", "92.00"), ("Accounts Payable", "credit", "92.00")]
    items = _open_payables(engine, cid)
    assert {(i["source_number"], i["source_type"], i["outstanding"]) for i in items} == {
        (number, "stock_goods_received", Decimal("920")), (number, "supplier_bill", Decimal("92"))}
    assert next(i for i in items if i["source_type"] == "stock_goods_received")["id"] == item["id"]


@pytest.mark.parametrize("path", ["immediate", "takeover", "draft"])
def test_one_bill_posting_for_all_three_paths(engine, owner, monkeypatch, path):
    """3. Each posting checks the payable it opened and rolls back a difference."""
    action, fields = "record_bill", _fields()
    if path == "takeover":
        _add_tax(engine, owner)
        fields.update(goods_received=_receive(engine, owner), lines=_taxed())
    elif path == "draft":
        _, result = _approve(engine, owner, action, _fields(currency="EUR", rate="1.25", submit=False))
        action, fields = "submit_bill", {"bill": result["data"]["number"]}

    open_item = payables.open_item
    differences = [{"party_id": None}] if path == "takeover" else [{"credit": Decimal("1")}]
    if path == "draft":
        differences = [{"currency": "USD"}, {"rate": Decimal("1")}, {"functional_debit": Decimal("1")},
                       {"functional_credit": Decimal("1")}]
    before = _open_payables(engine, _company(engine))
    for difference in differences:
        card = door.act(engine, action, fields, owner)
        assert card["kind"] == "card", card
        with monkeypatch.context() as patch:
            patch.setattr(payables, "open_item", lambda *a, **kw: replace(open_item(*a, **kw), **difference))
            refused = door.approve(engine, card["card_id"], card["digest"], owner)
        assert refused["code"] == "stale", refused
        assert refused["text"] == "Nothing was saved: The bill's payable changed; nothing was saved. Ask for a fresh card."
        assert _open_payables(engine, _company(engine)) == before
    if path != "draft":
        monkeypatch.setattr(payables, "open_item", lambda *a, **kw: replace(open_item(*a, **kw), rate=Decimal("9")))
    accepted, posted = _approve(engine, owner, action, fields)
    account, amount = {
        "immediate": ("Electricity", "920.00"),
        "takeover": ("Tax payable — INPUT10", "92.00"),
        "draft": ("Electricity", "1150.00"),
    }[path]
    assert _legs(posted) == [(account, "debit", amount), ("Accounts Payable", "credit", amount)]

    bill_id = _bill_row(engine, _company(engine), posted["data"]["number"])["id"]
    with engine.connect() as conn:
        key = conn.execute(select(models.posting.c.operation_key).where(
            models.posting.c.voucher_type == "supplier_bill", models.posting.c.voucher_id == bill_id)).scalar_one()
        expected_key = None if path == "draft" else conn.scalar(select(models.approval.c.operation_key).where(
            models.approval.c.id == accepted["card_id"]))
        assert key == expected_key


def test_a_huge_sent_rate_is_refused_in_purchases(engine, owner, monkeypatch):
    """4. Purchases checks the sent rate before invoking currency conversion."""
    conversions = _watch(monkeypatch, "currency.convert")
    out = door.act(engine, "record_bill", _fields(currency="EUR", rate="1" + "0" * MAX_INTEGER_DIGITS), owner)
    assert out.get("code") == "rate_too_large", out["kind"]
    assert out["field"] == "rate"
    assert out["text"] == f"A rate has at most {MAX_INTEGER_DIGITS} digits before the decimal point."
    assert conversions == []


def test_a_code_with_spaces_reads_stripped(engine, owner):
    """5. Guard the existing EUR card for padded currency with custom and stored rates."""
    for code in (" eur ", " " * 14 + "eur "):
        card = door.act(engine, "record_bill", _fields(currency=code, rate="1.25"), owner)
        assert card["kind"] == "card", card
        assert any("1 EUR = 1.25 USD (custom)" == row["value"] for row in card["rows"])

        assert not _read_keys(engine, card, "currency_rate")
    with engine.begin() as conn:
        if is_enabled(conn, "exchange_rates"):
            disable_plugin(conn, "exchange_rates")
    _approve(engine, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.25", "date": BILL_DATE})
    card = door.act(engine, "record_bill", _fields(currency=" eur "), owner)
    assert card["kind"] == "card", card
    assert any(row["value"] == "1 EUR = 1.25 USD (stored 21 Oct 2026)" for row in card["rows"])
    with engine.connect() as conn:
        row_id = conn.execute(select(currency_rate.c.id).where(
            currency_rate.c.currency == "EUR", currency_rate.c.rate_date == date.fromisoformat(BILL_DATE))).scalar_one()
    assert _read_keys(engine, card, "currency_rate") == {row_id}

    _approve(engine, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.50", "date": BILL_DATE})
    fresh = door.approve(engine, card["card_id"], card["digest"], owner)
    assert fresh["kind"] == "card" and fresh["replaces"], fresh
    assert any(row["value"] == "1 EUR = 1.5 USD (stored 21 Oct 2026)" for row in fresh["rows"])
    assert _read_keys(engine, fresh, "currency_rate") == {row_id}
    assert _open_payables(engine, _company(engine)) == []


@pytest.mark.parametrize("audit_number", [True, False])
def test_take_over_with_stock_off_still_refuses(engine, owner, monkeypatch, audit_number):
    """6. A takeover always prevents reversal, even with an incomplete audit record."""
    _add_tax(engine, owner)
    receipt = _receive(engine, owner)
    cid = _company(engine)
    voucher_id = _open_payables(engine, cid)[0]["source_id"]
    if not audit_number:
        monkeypatch.setattr(payables, "audit", lambda *a, **kw: None)
    _, posted = _approve(engine, owner, "record_bill", _fields(goods_received=receipt, lines=_taxed()))
    number = posted["data"]["number"]
    calls = _watch(monkeypatch, "stock.receipt_of_voucher")
    out = door.act(engine, "cancel_bill", {"bill": number}, owner)
    assert out["code"] == "took_over_receipt" and receipt in out["text"], out
    service = REGISTRY.services["stock.receipt_of_voucher"]

    def unavailable(ctx, inp):
        raise Refusal("Receipt lookup failed.", "service_output")

    with monkeypatch.context() as patch:
        patch.setitem(REGISTRY.services, "stock.receipt_of_voucher", replace(service, fn=unavailable))
        failed = door.act(engine, "cancel_bill", {"bill": number}, owner)
        patch.setitem(REGISTRY.services, "stock.receipt_of_voucher", replace(service, fn=lambda ctx, inp: {"number": None}))
        unnumbered = door.act(engine, "cancel_bill", {"bill": number}, owner)
        assert unnumbered.get("code") == "took_over_receipt"
        assert (receipt in unnumbered["text"]) == audit_number
    with engine.begin() as conn:
        for app in ("manufacturing", "warehouse", "stock"):
            disable_plugin(conn, app)
    out = door.act(engine, "cancel_bill", {"bill": number}, owner)
    assert out.get("code") == "took_over_receipt" and number in out["text"], out
    assert (receipt in out["text"]) == audit_number
    assert _bill_row(engine, cid, number)["status"] == "submitted"
    assert calls and all(call == {"voucher_id": voucher_id} for call in calls)
    assert failed["code"] == "service_output"


def test_purchase_reads_use_the_published_contract():
    """3, 7. Check table ownership, helper imports, presence checks and the shared posting site."""
    root = Path(bills.__file__).parent
    findings = check_imports.run(Target(PLUGIN, package=root), None)
    assert not findings, findings


def test_bill_posting_and_conversion_sites():
    """3, 7. All bill paths share a single payable comparison, post and conversion wrapper."""
    root = Path(bills.__file__).parent
    sources = {p.name: ast.parse(p.read_text()) for p in root.glob("*.py")}
    calls = [ast.unparse(n.func) for name in ("bills.py", "submit.py") for n in ast.walk(sources[name])
             if isinstance(n, ast.Call)]
    assert calls.count("ledger.post") == calls.count("payables.open_item") == 1
    names = [n.name for tree in sources.values() for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]
    assert names.count("_convert") == names.count("_normalize_sent_rate") == 1
    for name in ("bills.py", "order_changes.py", "orders.py"):
        assert "is_enabled" in ast.unparse(sources[name])
    bill_source = ast.unparse(sources["bills.py"])
    assert "pack_for_country('US')" in bill_source
    assert "BeforeValidator(upper_code)" in bill_source


def test_bill_tax_follows_the_pack_for_the_country(engine, owner, monkeypatch):
    """7. The country selects the pack whose presence controls the refusal."""
    _add_tax(engine, owner)
    packs = {"US": PLUGIN.name}
    monkeypatch.setattr(bills, "pack_for_country", packs.get)
    refused = door.act(engine, "record_bill", _fields(lines=_taxed()), owner)
    assert refused["code"] == "tax_not_for_us_bill"
    packs["US"] = "uninstalled_pack"
    assert door.act(engine, "record_bill", _fields(lines=_taxed()), owner)["kind"] == "card"
    packs.clear()
    assert door.act(engine, "record_bill", _fields(lines=_taxed()), owner)["kind"] == "card"
