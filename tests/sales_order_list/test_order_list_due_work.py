"""The daily run's back-ordered lines: count, lines and summary, the empty answer, and the service models."""
from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from erpclaw_core.common import company_ctx
from erpclaw_sales.order_list import (BACK_ORDERED_LINES, BackOrderedLinesIn, BackOrderedLinesOut,
                                      back_ordered_lines_fn)

from order_books import deliver, order, stocked


def _run(b, day: date | None = None, at: date | None = None):
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company, business_date=day)
        return BackOrderedLinesOut.model_validate(back_ordered_lines_fn(ctx, BackOrderedLinesIn(date=at)))


def test_empty_answer_has_no_words(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    order(b, qty=6, delivery="2026-11-20")
    out = _run(b, date(2026, 11, 17))
    assert out.count == 0, out
    assert out.lines == [], out
    assert out.summary == "", out


def test_lines_past_their_delivery_date_with_goods_due(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    first = order(b, qty=70, delivery="2026-11-16")
    deliver(b, first, 60)
    second = order(b, qty=6, delivery="2026-11-15")
    out = _run(b, date(2026, 11, 17))
    assert out.count == 2, out
    assert [(ln.order, ln.line, ln.item, ln.due) for ln in out.lines] == [
        (second, 1, "Copper Wire", "6"), (first, 1, "Copper Wire", "10")], out
    assert [ln.delivery_date for ln in out.lines] == [date(2026, 11, 15), date(2026, 11, 16)], out
    assert out.summary == ("2 sales order lines are past their delivery date with goods still due; the oldest "
                           "was due on 15 Nov 2026."), out.summary


def test_single_line_summary(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    order(b, qty=70, delivery="2026-11-16")
    out = _run(b, date(2026, 11, 17))
    assert out.count == 1, out
    assert out.summary == ("1 sales order line is past its delivery date with goods still due; it was due on "
                           "16 Nov 2026."), out.summary


def test_input_date_sets_the_day(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    order(b, qty=6, delivery="2026-11-16")
    assert _run(b, date(2026, 11, 15), date(2026, 11, 17)).count == 1
    assert _run(b, date(2026, 11, 17), date(2026, 11, 15)).count == 0


def test_fully_delivered_lines_stay_out(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    number = order(b, qty=6, delivery="2026-11-15")
    deliver(b, number)
    out = _run(b, date(2026, 11, 17))
    assert out.count == 0 and out.summary == "", out


def test_service_registration_shape():
    assert BACK_ORDERED_LINES.name == "back_ordered_lines"
    assert BACK_ORDERED_LINES.effect == "read"
    assert BACK_ORDERED_LINES.input_model is BackOrderedLinesIn
    assert BACK_ORDERED_LINES.output_model is BackOrderedLinesOut
    assert set(BackOrderedLinesIn.model_fields) == {"date"}
    assert set(BackOrderedLinesOut.model_fields) >= {"count", "summary"}
    with pytest.raises(ValidationError):
        BackOrderedLinesIn.model_validate({"date": "2026-11-17", "other": 1})
