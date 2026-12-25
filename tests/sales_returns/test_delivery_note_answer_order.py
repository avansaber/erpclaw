"""The delivery note read, checked as a read is: its amounts must stand in its text in the order of the text, line by
line (the quantity of a line, then what was taken back from it), in every format."""
from __future__ import annotations

from datetime import date

import pytest

from erpclaw_core.common import company_ctx
from erpclaw_core.contracts import check_answer
from erpclaw_sales_documents.order_documents import DELIVERY_CONTRACT, DeliveryNoteDocument

from sales_return_books import fresh, returns


def _answer(b, delivery: str, form: str):
    """The read with its contract, then the answer check: the answer and the amounts that cross."""
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company, business_date=date(2026, 11, 15))
        result = DELIVERY_CONTRACT.run(ctx, DeliveryNoteDocument(delivery=delivery, format=form))
    return result, check_answer(DELIVERY_CONTRACT, result)


def _two_lines(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    _, made = b.run("create_sales_order", customer="Hooli",
                    items=[{"item": "Copper Wire", "quantity": "7"}, {"item": "Circuit Board", "quantity": "3"}],
                    delivery_date="2026-11-16")
    assert made.status == "committed", made.text
    _, note = b.run("deliver_order", order=made.data["number"])
    assert note.status == "committed", note.text
    return b, note.data["number"]


@pytest.mark.parametrize("form", ["html", "text", "pdf"])
def test_part_taken_back_on_the_first_line(engine, monkeypatch, form):
    b, number = _two_lines(engine, monkeypatch)
    returns(b, number, "Copper Wire", "2")
    result, amounts = _answer(b, number, form)
    assert [(a["what"], a["of"], a["value"]) for a in amounts] == [
        ("quantity", "line 1", "7"), ("returned", "line 1", "2"), ("quantity", "line 2", "3")]
    assert "line 1 Copper Wire 7 (2 returned), line 2 Circuit Board 3" in result.text, result.text


@pytest.mark.parametrize("form", ["html", "text"])
def test_part_taken_back_on_the_last_line(engine, monkeypatch, form):
    b, number = _two_lines(engine, monkeypatch)
    returns(b, number, "Circuit Board", "1")
    result, amounts = _answer(b, number, form)
    assert [(a["what"], a["of"], a["value"]) for a in amounts] == [
        ("quantity", "line 1", "7"), ("quantity", "line 2", "3"), ("returned", "line 2", "1")]


@pytest.mark.parametrize("form", ["html", "text"])
def test_one_line_taken_back(engine, monkeypatch, form):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    _, made = b.run("create_sales_order", customer="Hooli", items=[{"item": "Copper Wire", "quantity": "7"}],
                    delivery_date="2026-11-16")
    _, note = b.run("deliver_order", order=made.data["number"])
    number = note.data["number"]
    returns(b, number, "Copper Wire", "2")
    _, amounts = _answer(b, number, form)
    assert [(a["what"], a["of"], a["value"]) for a in amounts] == [
        ("quantity", "line 1", "7"), ("returned", "line 1", "2")]
