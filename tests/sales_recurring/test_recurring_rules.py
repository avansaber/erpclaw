"""Recurring invoices follow the decided rules."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from test_recurring_make import _invoice_by_number, _owner, _play, _read, _refuse, _runs, _schedule


def test_n4_create_without_start_date_fills_today(engine, monkeypatch):
    owner = _owner(engine)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    card = door.act(engine, "create_recurring_invoice",
                    {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2"}],
                     "unit": "month"}, owner)
    assert card["kind"] == "card", card
    assert any(r["label"] == "Start" and "15 Nov 2026" in r["value"] for r in card["rows"]), card["rows"]
    filled = {e["field"]: e["value"] for e in card.get("filled_in", [])}
    assert filled.get("start_date") == "2026-11-15", card.get("filled_in")
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    number = posted["data"]["number"]
    assert _schedule(engine, number)["start_date"] == date(2026, 11, 15)


def test_n3_future_make_refused_today_makes_list_future_answers(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                       "unit": "month", "start_date": "2026-11-15"}, monkeypatch, "2026-11-15")
    number = posted["data"]["number"]
    out = _read(engine, owner, "list_due_invoices", {"date": "2026-11-16"}, monkeypatch, "2026-11-15")
    assert out["data"]["count"] == 1
    out = _refuse(engine, owner, "make_due_invoices", {"date": "2026-11-16"}, monkeypatch, "2026-11-15")
    assert out["code"] == "future_date"
    assert out["text"] == "Invoices can't be made for a future date."
    assert _runs(engine, number) == []
    _, made = _play(engine, owner, "make_due_invoices", {"date": "2026-11-15"}, monkeypatch, "2026-11-15")
    assert len(made["data"]["invoices"]) == 1


def test_n2_list_totals_include_tax(engine, monkeypatch):
    owner = _owner(engine)
    _play(engine, owner, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"},
          monkeypatch, "2026-11-15")
    card, posted = _play(engine, owner, "create_recurring_invoice",
                         {"customer": "Hooli",
                          "items": [{"item": "Copper Wire", "quantity": "1", "taxes": ["VAT"]}],
                          "unit": "month", "start_date": "2026-11-15"}, monkeypatch, "2026-11-15")
    assert posted["data"]["total"] == "33.60"
    assert any(r["label"] == "Total" and "33.60" in r["value"] for r in card["rows"]), card["rows"]
    out = _read(engine, owner, "list_recurring_invoices", {}, monkeypatch, "2026-11-15")
    assert out["data"]["rows"][0]["total"] == "33.60"
    assert out["amounts"][0]["value"] == "33.60"
    out = _read(engine, owner, "list_due_invoices", {"date": "2026-11-15"}, monkeypatch, "2026-11-15")
    assert out["data"]["rows"][0]["total"] == "33.60"
    assert out["amounts"][0]["value"] == "33.60"
    _, made = _play(engine, owner, "make_due_invoices", {"date": "2026-11-15"}, monkeypatch, "2026-11-15")
    assert made["data"]["invoices"][0]["total"] == "33.60"
    inv = _invoice_by_number(engine, made["data"]["invoices"][0]["invoice"])
    assert inv["total"] == Decimal("33.60")


def test_n1_change_rate_checked_like_create(engine, monkeypatch):
    owner = _owner(engine)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                       "unit": "month", "start_date": "2026-12-01"}, monkeypatch, "2026-11-15")
    number = posted["data"]["number"]
    out = _refuse(engine, owner, "change_recurring_invoice",
                  {"recurring": number,
                   "items": [{"item": "Copper Wire", "quantity": "1", "rate": "2000000.00"}]},
                  monkeypatch, "2026-11-15")
    assert out["code"] == "rate_excessive"
    out = _refuse(engine, owner, "change_recurring_invoice",
                  {"recurring": number,
                   "items": [{"item": "Copper Wire", "quantity": "1", "rate": "500.00"}]},
                  monkeypatch, "2026-11-15")
    assert out["code"] == "rate_excessive"
    out = _refuse(engine, owner, "create_recurring_invoice",
                  {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1",
                                                   "rate": "500.00"}],
                   "unit": "month", "start_date": "2026-12-01"}, monkeypatch, "2026-11-15")
    assert out["code"] == "rate_excessive"


def test_r6_ended_has_no_next_run_paused_keeps(engine, monkeypatch):
    owner = _owner(engine)
    _, pa = _play(engine, owner, "create_recurring_invoice",
                  {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                   "unit": "month", "start_date": "2026-12-01"}, monkeypatch, "2026-11-15")
    _play(engine, owner, "pause_recurring_invoice", {"recurring": pa["data"]["number"]},
          monkeypatch, "2026-11-15")
    out = _read(engine, owner, "list_recurring_invoices", {"state": "paused"}, monkeypatch, "2026-11-15")
    assert out["data"]["rows"][0]["next_run"] == "2026-12-01"
    assert "next 2026-12-01" in out["text"]
    _, en = _play(engine, owner, "create_recurring_invoice",
                  {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}],
                   "unit": "month", "start_date": "2026-12-01"}, monkeypatch, "2026-11-15")
    _play(engine, owner, "end_recurring_invoice", {"recurring": en["data"]["number"]},
          monkeypatch, "2026-11-15")
    out = _read(engine, owner, "list_recurring_invoices", {"state": "ended"}, monkeypatch, "2026-11-15")
    assert out["data"]["rows"][0]["next_run"] is None
    assert "next none" in out["text"]


def test_r5_list_and_make_share_cannot_for_short_stock(engine, monkeypatch):
    owner = _owner(engine)
    _play(engine, owner, "add_item",
          {"name": "Widget", "price": "50.00", "unit": "each", "kind": "stock",
           "valuation_method": "fifo"}, monkeypatch, "2026-11-15")
    _play(engine, owner, "create_recurring_invoice",
          {"customer": "Hooli", "items": [{"item": "Widget", "quantity": "1"}],
           "unit": "month", "start_date": "2026-11-15"}, monkeypatch, "2026-11-15")
    out = _read(engine, owner, "list_due_invoices", {}, monkeypatch, "2026-11-15")
    assert out["data"]["count"] == 1
    assert "cannot make:" in out["text"], out["text"]
    cannot_list = out["text"].split("cannot make: ")[1].split("\n")[0].strip()
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    card = door.act(engine, "make_due_invoices", {}, owner)
    assert card["kind"] == "card", card
    stuck = [r for r in card["rows"] if r["label"] == "Cannot make"]
    assert len(stuck) == 1, card["rows"]
    cannot_card = stuck[0]["value"].split(": ", 1)[1].strip()
    assert cannot_list == cannot_card


def test_stock_made_invoice_posts_cogs_and_inventory(engine, monkeypatch):
    owner = _owner(engine)
    _play(engine, owner, "add_item",
          {"name": "Widget", "price": "50.00", "unit": "each", "kind": "stock",
           "valuation_method": "fifo"}, monkeypatch, "2026-11-14")
    _play(engine, owner, "record_opening_stock",
          {"lines": [{"item": "Widget", "warehouse": "Main Warehouse",
                      "quantity": "10", "rate": "30.00"}]}, monkeypatch, "2026-11-14")
    _play(engine, owner, "create_recurring_invoice",
          {"customer": "Hooli", "items": [{"item": "Widget", "quantity": "1"}],
           "unit": "month", "start_date": "2026-11-15"}, monkeypatch, "2026-11-15")
    _, made = _play(engine, owner, "make_due_invoices", {"date": "2026-11-15"},
                    monkeypatch, "2026-11-15")
    assert made["data"]["invoices"][0]["total"] == "50.00"
    assert made["ledger"], made
    legs = [(ln["account"], ln["side"], ln["amount"]) for entry in made["ledger"]
            for ln in entry["lines"]]
    assert ("5100", "debit", "30.00") in legs, legs
    assert ("1300", "credit", "30.00") in legs, legs
