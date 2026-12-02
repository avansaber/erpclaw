"""A model that breaks the schema is refused by validation."""
from __future__ import annotations

import datetime as dt

import pytest
from pydantic import ValidationError

from erpclaw_core.documents import DocumentModel, Link, MoneyBlock, Party, PricedLine


def _base(**more) -> dict:
    fields = {
        "kind": "invoice",
        "template": "invoice-pdf/1",
        "title": "Invoice",
        "number": "INV-2026-00001",
        "date": dt.date(2026, 11, 15),
        "currency": "USD",
        "file_word": "Invoice",
        "references": ["INV-2026-00001, dated 15 Nov 2026, due 15 Dec 2026."],
    }
    fields.update(more)
    return fields


def test_unknown_key_refused():
    with pytest.raises(ValidationError):
        DocumentModel(**_base(unknown_field="x"))


def test_bad_amount_refused():
    with pytest.raises(ValidationError):
        PricedLine(item="Gadget", quantity="1", rate="10.00", amount="not-a-number")
    with pytest.raises(ValidationError):
        MoneyBlock(subtotal="abc", tax_currency="USD", total="10.00")


def test_plain_http_link_refused():
    with pytest.raises(ValidationError):
        Link(label="Pay", url="http://pay.example.test/p/1")


def test_four_parties_refused():
    parties = [Party(label=f"P{num}", name=f"Name {num}") for num in range(4)]
    with pytest.raises(ValidationError):
        DocumentModel(**_base(parties=parties))


def test_bad_currency_and_table_refused():
    with pytest.raises(ValidationError):
        DocumentModel(**_base(currency="usd"))
    with pytest.raises(ValidationError):
        DocumentModel(**_base(references=[]))
