"""Quote a customer and change the quote. Through the door (act, approve, decline) on fresh made-up
books carrying the test mark."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from pydantic import Field
from sqlalchemy import select

from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, company_ctx
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown
from erpclaw_core.manifest import PUBLISHER, Capabilities, Events, Manifest, Source
from erpclaw_core.money import to_decimal
from erpclaw_core.plugins import REGISTRY, Plugin, Registry, call_service, install_record
from erpclaw_sales_quotes import tables as q

from conftest import drop_everything, empty_books

D = Decimal


def _play(eng, owner, action, fields, day, monkeypatch):
    """One approved card on the given business day."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    """Stark Manufacturing in USD, two customers, two service items (refit at 2000.00, Copper Wire at 28.00),
    so the first quote is EST-2026-00001. Today is 2026-11-17."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Stark Manufacturing", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              "2025-01-01", monkeypatch)
        for name in ("Bright Dental", "Hooli"):
            _play(eng, owner, "add_customer", {"name": name}, "2025-01-01", monkeypatch)
        for name, price in (("refit", "2000.00"), ("Copper Wire", "28.00")):
            _play(eng, owner, "add_item",
                  {"name": name, "price": price, "unit": "each", "kind": "service"},
                  "2025-01-01", monkeypatch)
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-17")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    return [(row["label"], row["value"]) for row in card["rows"]]


def _estimate(eng, number):
    with eng.connect() as conn:
        return conn.execute(select(q.estimate).where(q.estimate.c.number == number)).mappings().first()


def _lines(eng, estimate_id):
    with eng.connect() as conn:
        return conn.execute(select(q.estimate_line).where(
            q.estimate_line.c.estimate_id == estimate_id).order_by(q.estimate_line.c.line_no)).mappings().all()


def _postings(eng):
    with eng.connect() as conn:
        return conn.execute(select(m.posting.c.id)).all()


# 1. create the worked example

def test_create_quote_posts_nothing_and_stores_rows(books):
    eng, owner = books
    card = door.act(eng, "create_estimate",
                    {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Create an estimate"
    assert ("Customer", "Bright Dental") in _rows(card)
    assert ("Item", "1 x refit @ 2,000.00 = 2,000.00") in _rows(card)
    assert ("Total", "2,000.00 USD") in _rows(card)
    assert ("Date", "17 Nov 2026") in _rows(card)
    assert ("Valid till", "17 Dec 2026") in _rows(card)
    assert [row for row in card["rows"] if row["label"] == "Total"][0]["amounts"] == ["2000.00"]
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    assert ("valid_till", "2026-12-17") in [(e["field"], e["value"]) for e in card["filled_in"]]
    assert "business_date" not in card  # a dateless write

    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "EST-2026-00001", "total": "2000.00"}
    assert posted["text"] == ("Saved quote EST-2026-00001 for Bright Dental: 2,000.00 USD, "
                              "valid till 17 Dec 2026.")
    assert posted["amounts"] == [{"what": "total", "of": "EST-2026-00001", "value": "2000.00",
                                  "currency": "USD"}]
    assert posted["ledger"] == []
    assert _postings(eng) == []

    est = _estimate(eng, "EST-2026-00001")
    assert (est["total"], est["status"], est["posting_date"], est["valid_till"], est["currency"]) == (
        D("2000.00"), "open", date(2026, 11, 17), date(2026, 12, 17), "USD")
    assert est["converted_invoice_id"] is None and est["operation_key"]
    (line,) = _lines(eng, est["id"])
    assert (line["line_no"], line["quantity"], line["rate"], line["amount"]) == (
        1, D("1"), D("2000.00"), D("2000.00"))


def test_create_two_lines_sums_and_numbers_lines(books, monkeypatch):
    eng, owner = books
    posted = _play(eng, owner, "create_estimate",
                   {"customer": "Hooli", "items": [{"item": "refit", "quantity": "1"},
                                                   {"item": "Copper Wire", "quantity": "2"}],
                    "notes": "Fitted next week."},
                   "2026-11-17", monkeypatch)
    assert posted["data"] == {"number": "EST-2026-00001", "total": "2056.00"}
    est = _estimate(eng, "EST-2026-00001")
    assert [ (ln["line_no"], ln["amount"]) for ln in _lines(eng, est["id"])] == [
        (1, D("2000.00")), (2, D("56.00"))]
    card = door.act(eng, "change_estimate", {"estimate": "EST-2026-00001", "notes": "hi"}, owner)
    assert ("Notes", "hi") in _rows(card)


# 2. change reprices at today's list

def test_change_reprices_at_todays_list(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
          "2026-11-17", monkeypatch)
    with eng.begin() as conn:  # the list moves before the change
        conn.execute(m.item.update().where(m.item.c.name == "refit").values(standard_rate=D("2200.00")))
    card = door.act(eng, "change_estimate",
                    {"estimate": "EST-2026-00001", "items": [{"item": "refit", "quantity": "1"}]}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Change estimate EST-2026-00001"
    assert ("Total", "2,200.00 USD") in _rows(card)
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "EST-2026-00001", "total": "2200.00"}
    assert posted["ledger"] == []
    est = _estimate(eng, "EST-2026-00001")
    assert (est["total"], est["status"]) == (D("2200.00"), "open")
    (line,) = _lines(eng, est["id"])
    assert (line["rate"], line["amount"]) == (D("2200.00"), D("2200.00"))


def test_change_extends_validity(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
          "2026-11-17", monkeypatch)
    card = door.act(eng, "change_estimate", {"estimate": "EST-2026-00001", "valid_days": 60}, owner)
    assert ("Valid till", "16 Jan 2027") in _rows(card)
    assert ("Total", "2,000.00 USD") in _rows(card)  # lines kept, total kept
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["data"] == {"number": "EST-2026-00001", "total": "2000.00"}
    assert _estimate(eng, "EST-2026-00001")["valid_till"] == date(2027, 1, 16)


# 3. valid_till before the quote date

def test_valid_till_before_quote_date_is_refused(books):
    eng, owner = books
    refused = door.act(eng, "create_estimate",
                       {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}],
                        "valid_till": "2026-11-16"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "valid_till_before_date")
    assert refused["text"] == "Valid till date cannot be before the quote date."
    assert _estimate(eng, "EST-2026-00001") is None


# 4. expiry is derived at read time

def test_expired_lists_under_expired_only(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}], "valid_days": 1},
          "2026-11-16", monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-18")
    expired = door.act(eng, "list_estimates", {"status": "expired"}, owner)
    assert expired["kind"] == "read", expired
    assert [row["number"] for row in expired["data"]["rows"]] == ["EST-2026-00001"]
    assert expired["amounts"] == [{"what": "total", "of": "EST-2026-00001", "value": "2000.00",
                                   "currency": "USD"}]
    opened = door.act(eng, "list_estimates", {"status": "open"}, owner)
    assert opened["data"] == {"rows": []}
    assert opened["text"] == "Open quotes: none."
    default = door.act(eng, "list_estimates", {}, owner)
    assert default["data"] == {"rows": []}


def test_list_filters(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
          "2026-11-17", monkeypatch)
    _play(eng, owner, "create_estimate",
          {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}]},
          "2026-11-17", monkeypatch)
    _play(eng, owner, "change_estimate", {"estimate": "EST-2026-00002", "status": "lost"},
          "2026-11-17", monkeypatch)
    opened = door.act(eng, "list_estimates", {"status": "open"}, owner)
    assert [row["number"] for row in opened["data"]["rows"]] == ["EST-2026-00001"]
    assert opened["text"] == ("Open quotes: EST-2026-00001 for Bright Dental, 2,000.00 USD, "
                              "valid till 17 Dec 2026.")
    lost = door.act(eng, "list_estimates", {"status": "lost", "customer": "Hooli"}, owner)
    assert [row["number"] for row in lost["data"]["rows"]] == ["EST-2026-00002"]
    assert lost["text"].startswith("Lost quotes for Hooli: ")
    everything = door.act(eng, "list_estimates", {"status": "all"}, owner)
    assert [row["number"] for row in everything["data"]["rows"]] == ["EST-2026-00001", "EST-2026-00002"]
    assert "(lost)" in everything["text"]
    empty = door.act(eng, "list_estimates", {"status": "ordered"}, owner)
    assert empty["data"] == {"rows": []} and empty["amounts"] == []
    refused = door.act(eng, "list_estimates", {"customer": "Nobody Inc"}, owner)
    assert (refused["kind"], refused["code"], refused["next_action"]) == (
        "refusal", "customer_unknown", "add_customer")


# 5. unknown customer and item

def test_unknown_customer_and_item_are_refused(books):
    eng, owner = books
    refused = door.act(eng, "create_estimate",
                       {"customer": "Nobody Inc", "items": [{"item": "refit", "quantity": "1"}]}, owner)
    assert (refused["kind"], refused["code"], refused["next_action"]) == (
        "refusal", "customer_unknown", "add_customer")
    refused = door.act(eng, "create_estimate",
                       {"customer": "Bright Dental", "items": [{"item": "unobtainium", "quantity": "1"}]},
                       owner)
    assert (refused["kind"], refused["code"], refused["next_action"]) == (
        "refusal", "item_unknown", "add_item")
    refused = door.act(eng, "create_estimate",
                       {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "0"}]}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "bad_quantity")
    assert _estimate(eng, "EST-2026-00001") is None


# 6. a lost quote refuses change

def test_lost_quote_refuses_change(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
          "2026-11-17", monkeypatch)
    marked = _play(eng, owner, "change_estimate", {"estimate": "EST-2026-00001", "status": "lost"},
                   "2026-11-17", monkeypatch)
    assert marked["data"]["status"] == "lost"
    assert _estimate(eng, "EST-2026-00001")["status"] == "lost"
    for fields in ({"estimate": "EST-2026-00001", "items": [{"item": "refit", "quantity": "2"}]},
                   {"estimate": "EST-2026-00001", "status": "lost"},
                   {"estimate": "EST-2026-00001", "status": "open"}):
        refused = door.act(eng, "change_estimate", fields, owner)
        assert (refused["kind"], refused["code"]) == ("refusal", "estimate_not_open"), fields


def test_expired_quote_refuses_change(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}], "valid_days": 1},
          "2026-11-16", monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-18")
    refused = door.act(eng, "change_estimate",
                       {"estimate": "EST-2026-00001", "items": [{"item": "refit", "quantity": "1"}]}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "estimate_expired")
    refused = door.act(eng, "change_estimate", {"estimate": "EST-2026-00007"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "estimate_unknown")


# 7. the two services, through a planted consumer like the later converter

CONSUMER = "quote_consumer"


class ProbeEstimate(Input):
    estimate: str = Field(max_length=30)


def run_probe(ctx: Ctx, inp: ProbeEstimate) -> Result:
    out = call_service(ctx, CONSUMER, "sales_quotes.get_estimate", {"estimate_id": inp.estimate})
    sh = Shown(ctx.currency)
    total = f"{sh.amount(to_decimal(out['total']), 'total', out['number'])} {sh.currency}"
    return Result(f"Quote {out['number']} for {out['customer']}: {total}.", {"estimate": out}, [total],
                  sh.amounts)


class OrderQuote(Input):
    estimate: str = Field(max_length=30)
    invoice: str = Field(max_length=36)


def preview_order(ctx: Ctx, inp: OrderQuote) -> Preview:
    out = call_service(ctx, CONSUMER, "sales_quotes.get_estimate", {"estimate_id": inp.estimate})
    sh = Shown(ctx.currency)
    sh.line("Quote", out["number"])
    sh.line("Total", f"{sh.amount(to_decimal(out['total']))} {sh.currency}")
    sh.book("Nothing is posted.")
    sh.title("Order a planted quote")
    return Preview(sh.card(), out["id"] + out["status"] + out["total"])


def read_set_order(ctx: Ctx, inp: OrderQuote) -> list[tuple[str, str]]:
    out = call_service(ctx, CONSUMER, "sales_quotes.get_estimate", {"estimate_id": inp.estimate})
    return [("company", ctx.company_id), ("sales_estimate", out["id"]),
            *[("sales_estimate_line", ln["id"]) for ln in out["lines"]]]


def commit_order(ctx: Ctx, inp: OrderQuote, key: str) -> Result:
    out = call_service(ctx, CONSUMER, "sales_quotes.mark_ordered",
                       {"estimate_id": inp.estimate, "invoice_id": inp.invoice})
    return Result(f"Ordered {out['number']}.", {"number": out["number"]})


def order_by_key(ctx: Ctx, key: str) -> Result | None:
    return None


def _consumer_plugin() -> Plugin:
    contracts = [
        Contract("quote_probe", CONSUMER, "read", "Read a planted quote.", ProbeEstimate, run=run_probe,
                 amounts=("total",)),
        Contract("quote_order", CONSUMER, "write", "Order a planted quote.", OrderQuote,
                 preview=preview_order, commit=commit_order, find_by_operation_key=order_by_key,
                 read_set=read_set_order),
    ]
    return Plugin(manifest=Manifest(
        name=CONSUMER, version="1.0.0", publisher=PUBLISHER, distribution=f"erpclaw-{CONSUMER}",
        licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
        engine=">=0.0.1", after_core_revision="0004", depends={"sales_quotes": ">=0.0.1"}, conflicts=[],
        owned_tables=[], contracts={c.name: c.effect for c in contracts}, calls=[],
        events=Events(emits=[], consumes=[]), slots={}, voucher_types=[],
        capabilities=Capabilities(network=[], files=[]), metrics=[],
        uses=["sales_quotes.get_estimate", "sales_quotes.mark_ordered"]),
        kind="business-module", contracts=contracts, artifact_digest="0" * 64)


@pytest.fixture
def consumer(books, monkeypatch):
    eng, _ = books
    plugin = _consumer_plugin()
    Registry().fill([REGISTRY.plugins[n] for n in REGISTRY.order] + [plugin])
    monkeypatch.setitem(REGISTRY.plugins, plugin.name, plugin)
    for c in plugin.contracts:
        monkeypatch.setitem(REGISTRY.contracts, c.name, c)
        monkeypatch.setitem(REGISTRY.contract_plugin, c.name, plugin.name)
    with eng.begin() as conn:
        install_record(conn, plugin)
    return books


def test_services_read_and_flip_through_a_planted_consumer(consumer, monkeypatch):
    eng, owner = consumer
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
          "2026-11-17", monkeypatch)
    invoice = _play(eng, owner, "create_invoice",
                    {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
                    "2026-11-17", monkeypatch)
    with eng.connect() as conn:
        invoice_id = conn.execute(select(m.posting.c.voucher_id).where(
            m.posting.c.voucher_type == "sales_invoice").order_by(m.posting.c.seq.desc())).scalar_one()

    read = door.act(eng, "quote_probe", {"estimate": "EST-2026-00001"}, owner)
    assert read["kind"] == "read", read
    got = read["data"]["estimate"]
    assert (got["number"], got["customer"], got["total"], got["status"], got["valid_till"]) == (
        "EST-2026-00001", "Bright Dental", "2000.00", "open", "2026-12-17")
    assert [(ln["line_no"], ln["item"], ln["quantity"], ln["rate"], ln["amount"]) for ln in got["lines"]] == [
        (1, "refit", "1", "2000.00", "2000.00")]
    assert got["converted_invoice_id"] is None

    card = door.act(eng, "quote_order", {"estimate": "EST-2026-00001", "invoice": invoice_id}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    est = _estimate(eng, "EST-2026-00001")
    assert (est["status"], est["converted_invoice_id"]) == ("ordered", invoice_id)

    ordered = door.act(eng, "list_estimates", {"status": "ordered"}, owner)
    assert [row["number"] for row in ordered["data"]["rows"]] == ["EST-2026-00001"]
    refused = door.act(eng, "change_estimate",
                       {"estimate": "EST-2026-00001", "items": [{"item": "refit", "quantity": "1"}]}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "estimate_ordered")
    assert refused["text"] == f"Already converted to {invoice['data']['number']}."

    with eng.connect() as conn:  # the write service runs only in a commit
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            call_service(ctx, CONSUMER, "sales_quotes.mark_ordered",
                         {"estimate_id": "EST-2026-00001", "invoice_id": invoice_id})
    assert caught.value.code == "service_outside_commit"


# 8. valid_days and valid_till together

def test_valid_days_and_valid_till_together_are_refused(books, monkeypatch):
    eng, owner = books
    refused = door.act(eng, "create_estimate",
                       {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}],
                        "valid_days": 10, "valid_till": "2026-12-01"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "valid_both")
    assert refused["text"] == "Give either valid_days or valid_till, not both."
    _play(eng, owner, "create_estimate",
          {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]},
          "2026-11-17", monkeypatch)
    refused = door.act(eng, "change_estimate",
                       {"estimate": "EST-2026-00001", "valid_days": 10, "valid_till": "2026-12-01"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "valid_both")
    assert _estimate(eng, "EST-2026-00001")["valid_till"] == date(2026, 12, 17)


# the card is recomputed under locks: a list move supersedes it

def test_rate_move_between_card_and_approve_supersedes(books):
    eng, owner = books
    card = door.act(eng, "create_estimate",
                    {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]}, owner)
    assert ("Total", "2,000.00 USD") in _rows(card)
    with eng.begin() as conn:
        conn.execute(m.item.update().where(m.item.c.name == "refit").values(standard_rate=D("2100.00")))
    fresh = door.approve(eng, card["card_id"], card["digest"], owner)
    assert fresh["kind"] == "card" and fresh["replaces"] is True, fresh
    assert ("Total", "2,100.00 USD") in _rows(fresh)
    posted = door.approve(eng, fresh["card_id"], fresh["digest"], owner)
    assert posted["data"] == {"number": "EST-2026-00001", "total": "2100.00"}
    assert _estimate(eng, "EST-2026-00001")["total"] == D("2100.00")


# decline

def test_decline_saves_nothing(books):
    eng, owner = books
    card = door.act(eng, "create_estimate",
                    {"customer": "Bright Dental", "items": [{"item": "refit", "quantity": "1"}]}, owner)
    assert card["kind"] == "card", card
    declined = door.decline(eng, card["card_id"], owner)
    assert declined["kind"] == "declined", declined
    assert _estimate(eng, "EST-2026-00001") is None
    assert _postings(eng) == []
