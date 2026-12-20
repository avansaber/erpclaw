"""A rate too large for the money rule refuses with a code before any card or commit.

`set_exchange_rate` took a rate of any size; "1E+40" normalizes to 41 digits, the card showed, and the
commit died on the 40-character column. The custom rates of `create_invoice`, `record_payment`,
`record_bill` and `pay_supplier` reached `currency.convert`, whose rounding raised `InvalidOperation`.
The bound is the money rule's: a whole part of at most `MAX_INTEGER_DIGITS` digits.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.money import MAX_INTEGER_DIGITS
from erpclaw_core.plugins import call_service

from erpclaw_currency import tables as t

TODAY = "2026-11-15"
DAY = "2026-11-05"
CUSTOMER = "Berlin Kunde"
SUPPLIER = "Berlin Lieferant"
HUGE = "1E+25"
TOO_LARGE_TEXT = f"A rate has at most {MAX_INTEGER_DIGITS} digits before the decimal point."


def _approve(eng, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _approve(eng, owner, door.act(eng, "set_up_company", {
            "name": "Rate Size Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner))
        for action, fields in (("add_customer", {"name": CUSTOMER}),
                               ("add_supplier", {"name": SUPPLIER}),
                               ("add_item", {"name": "Widget", "price": "100.00"}),
                               ("set_exchange_rate", {"currency": "EUR", "rate": "1.085", "date": DAY})):
            _approve(eng, owner, door.act(eng, action, fields, owner))
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _refused_with_code(eng, owner, action, fields, code):
    """The action refuses with `code`; on a card, the approval must refuse with it too, never raise."""
    out = door.act(eng, action, fields, owner)
    if out["kind"] == "card":
        out = door.approve(eng, out["card_id"], out["digest"], owner)
    assert (out["kind"], out.get("code")) == ("refusal", code), out
    return out


# ---------------------------------------------------------------- set_exchange_rate


@pytest.mark.parametrize("rate", ["1E+40", "1E+30", "1E+15", "1000000000000000", "1000000000000000.5"])
def test_set_rate_too_large_refuses_before_the_card(books, rate):
    eng, owner = books
    out = _refused_with_code(eng, owner, "set_exchange_rate",
                             {"currency": "EUR", "rate": rate, "date": DAY}, "rate_too_large")
    assert out["text"] == TOO_LARGE_TEXT
    with eng.connect() as conn:
        stored = [format(r, "f") for r in conn.execute(select(t.currency_rate.c.rate)).scalars()]
    assert stored == ["1.085"]


def test_set_rate_at_the_bound_still_stores(books):
    eng, owner = books
    rate = "9" * MAX_INTEGER_DIGITS + ".12345678"
    posted = _approve(eng, owner, door.act(eng, "set_exchange_rate",
                                           {"currency": "EUR", "rate": rate, "date": DAY}, owner))
    assert posted["data"]["rate"] == rate


# ---------------------------------------------------------------- the four custom rates


def test_create_invoice_huge_custom_rate_refuses(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    out = _refused_with_code(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Widget", "quantity": "1", "rate": "100.00"}],
        "currency": "EUR", "rate": HUGE}, "rate_too_large")
    assert out["text"] == TOO_LARGE_TEXT


def test_record_payment_huge_custom_rate_refuses(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    posted = _approve(eng, owner, door.act(eng, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Widget", "quantity": "1", "rate": "100.00"}],
        "currency": "EUR"}, owner))
    out = _refused_with_code(eng, owner, "record_payment", {
        "invoice": posted["data"]["number"], "amount": "100.00", "currency": "EUR", "rate": HUGE},
        "rate_too_large")
    assert out["text"] == TOO_LARGE_TEXT


def test_record_bill_huge_custom_rate_refuses(books):
    eng, owner = books
    out = _refused_with_code(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "100.00"}],
        "date": DAY, "currency": "EUR", "rate": HUGE}, "rate_too_large")
    assert out["text"] == TOO_LARGE_TEXT


def test_pay_supplier_huge_custom_rate_refuses(books):
    eng, owner = books
    _approve(eng, owner, door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "100.00"}],
        "date": DAY, "currency": "EUR"}, owner))
    out = _refused_with_code(eng, owner, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "100.00", "currency": "EUR", "rate": HUGE, "date": DAY},
        "rate_too_large")
    assert out["text"] == TOO_LARGE_TEXT


# ---------------------------------------------------------------- the two services


def _consumer(monkeypatch):
    from erpclaw_core.manifest import Capabilities, Manifest, PUBLISHER, Source
    from erpclaw_core.plugins import Plugin
    from service_plugins import register

    name = "ratesizetest"
    manifest = Manifest(name=name, version="1.0.0", publisher=PUBLISHER,
                        distribution=f"erpclaw-{name}", licence="GPL-3.0-only",
                        source=Source(repository="workspace", commit="workspace"), engine=">=0.0.1",
                        after_core_revision="0004", depends={"currency": ">=0.0.1"}, conflicts=[],
                        owned_tables=[], contracts={}, calls=[], slots={},
                        voucher_types=[], capabilities=Capabilities(network=[], files=[]), metrics=[],
                        uses=["currency.lookup_rate", "currency.convert"])
    register(monkeypatch, Plugin(manifest=manifest, kind="business-module", artifact_digest="0" * 64))
    return name


def _convert(eng, monkeypatch, value, rate):
    caller = _consumer(monkeypatch)
    with eng.connect() as conn:
        return call_service(company_ctx(conn), caller, "currency.convert",
                            {"amount": {"value": value, "currency": "EUR"}, "rate": rate, "currency": "USD"})


@pytest.mark.parametrize("rate", [HUGE, "1E+15"])
def test_convert_refuses_a_rate_too_large(books, monkeypatch, rate):
    eng, _ = books
    with pytest.raises(Refusal) as err:
        _convert(eng, monkeypatch, "100.00", rate)
    assert (err.value.code, err.value.message) == ("rate_too_large", TOO_LARGE_TEXT)


def test_convert_refuses_a_result_too_large(books, monkeypatch):
    """Both inside the bound, but the product is past it: refused, never an InvalidOperation."""
    eng, _ = books
    with pytest.raises(Refusal) as err:
        _convert(eng, monkeypatch, "999999999999999.99", "9" * MAX_INTEGER_DIGITS)
    assert (err.value.code, err.value.message) == ("bad_amount", "An amount is not valid: amount too large.")


def test_convert_just_under_the_bound_still_converts(books, monkeypatch):
    eng, _ = books
    out = _convert(eng, monkeypatch, "100.00", "1E+12")
    assert out["value"] == {"value": "100000000000000.00", "currency": "USD"}


def test_lookup_refuses_a_stored_rate_too_large(books, monkeypatch):
    """A rate stored before the bound (it fits the column) is refused at the lookup, not passed on."""
    eng, _ = books
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        conn.execute(t.currency_rate.insert().values(id=new_id(), company_id=ctx.company_id, currency="EUR",
                                                     rate_date=date(2026, 11, 10), rate="1" + "0" * 30))
    caller = _consumer(monkeypatch)
    with eng.connect() as conn:
        with pytest.raises(Refusal) as err:
            call_service(company_ctx(conn), caller, "currency.lookup_rate", {"currency": "EUR", "date": "2026-11-12"})
    assert (err.value.code, err.value.message) == (
        "rate_too_large", "The rate stored for EUR from 10 Nov 2026 has more than 15 digits before the decimal point. "
                          "Set a new rate.")
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        found = call_service(ctx, caller, "currency.lookup_rate",
                             {"currency": "EUR", "date": "2026-11-06"})
        row_id = conn.execute(select(t.currency_rate.c.id).where(
            t.currency_rate.c.company_id == ctx.company_id, t.currency_rate.c.currency == "EUR",
            t.currency_rate.c.rate_date == date.fromisoformat(DAY))).scalar_one()
    assert found == {"id": row_id, "rate": "1.085", "rate_date": DAY}
