"""One document model for text, HTML and PDF.

A plugin builds this model from its own rows and the hub renders it. The
model carries no company: the branding supplies the name, the profile and
the logo, so a later document reuses the same renderers unchanged.
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from ..contracts import ServiceModel
from ..money import MoneyError, to_decimal

DOCUMENT_MODEL = "document-model/1"

_KIND = re.compile(r"^[a-z][a-z0-9_]*$")
_TEMPLATE = re.compile(r"^[a-z0-9-]+\/[0-9]+$")
_NUMBER = re.compile(r"^[A-Z0-9-]+$")
_FILE_WORD = re.compile(r"^[A-Za-z0-9-]+$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_TABLE_KEY = re.compile(r"^[A-Za-z0-9_]+$")


def _decimal_text(value) -> str:
    """Exact decimal text, stripped: floats and true/false values are refused."""
    if isinstance(value, bool):
        raise ValueError("an amount must be exact decimal text, never true or false")
    if isinstance(value, float):
        raise ValueError("an amount must be exact decimal text, never floating point")
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        text = value.strip()
        try:
            to_decimal(text)
        except MoneyError as exc:
            raise ValueError(f"'{value}' is not a number") from exc
        return text
    raise ValueError(f"unsupported amount type {type(value).__name__}")


AmountText = Annotated[str, "amount"]


def _check_amount(value: str | None) -> str | None:
    if value is None:
        return None
    return _decimal_text(value)


class Address(ServiceModel):
    """A postal address inside a party block."""

    line1: str | None = Field(default=None, min_length=1, max_length=200)
    line2: str | None = Field(default=None, min_length=1, max_length=200)
    city: str | None = Field(default=None, min_length=1, max_length=100)
    postcode: str | None = Field(default=None, min_length=1, max_length=20)
    country: str | None = Field(default=None, min_length=1, max_length=60)


class Party(ServiceModel):
    """One party block: a label, a name, and optional contact and address."""

    label: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=200)
    email: str | None = Field(default=None, min_length=1, max_length=200)
    city: str | None = Field(default=None, min_length=1, max_length=100)
    address: Address | None = None


class PricedLine(ServiceModel):
    """One priced line: exact decimal text for quantity, rate and amount."""

    item: str = Field(min_length=1, max_length=500)
    quantity: str = Field(min_length=1, max_length=40)
    unit: str = Field(default="unit", min_length=1, max_length=40)
    rate: str = Field(min_length=1, max_length=40)
    amount: str = Field(min_length=1, max_length=40)

    @field_validator("quantity", "rate", "amount", mode="before")
    @classmethod
    def _amounts(cls, value):
        return _decimal_text(value)


class TableColumn(ServiceModel):
    """One named column of a table: its key, heading, width and alignment."""

    key: str = Field(min_length=1, max_length=40, pattern=_TABLE_KEY.pattern)
    title: str = Field(min_length=1, max_length=100)
    width: int = Field(default=3, ge=1, le=10)
    align: Literal["left", "right"] = "left"


class Table(ServiceModel):
    """A table with named columns: plain text only, no money in it."""

    columns: list[TableColumn] = Field(min_length=1, max_length=8)
    rows: list[dict[str, str]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _rows_match(self):
        keys = {column.key for column in self.columns}
        if len(keys) != len(self.columns):
            raise ValueError("table column keys must be unique")
        for row in self.rows:
            for key, value in row.items():
                if key not in keys:
                    raise ValueError(f"table row holds unknown column '{key}'")
                if not isinstance(value, str) or len(value) > 500:
                    raise ValueError("table cells are text of at most 500 characters")
        return self


class TaxRow(ServiceModel):
    """One tax row: its name, base and amount in the money block currency."""

    name: str = Field(min_length=1, max_length=60)
    base: str = Field(min_length=1, max_length=40)
    amount: str = Field(min_length=1, max_length=40)
    included: bool = False
    rate: str | None = Field(default=None, min_length=1, max_length=20)

    @field_validator("base", "amount", mode="before")
    @classmethod
    def _amounts(cls, value):
        return _decimal_text(value)

    @field_validator("rate", mode="before")
    @classmethod
    def _rate(cls, value):
        if value is None:
            return None
        return _decimal_text(value)


class MoneyBlock(ServiceModel):
    """The money block: subtotal, one discount row, taxes, total, paid, one row of money given back, due."""

    subtotal: str = Field(min_length=1, max_length=40)
    discount: str | None = Field(default=None, min_length=1, max_length=40)
    taxes: list[TaxRow] = Field(default_factory=list)
    tax_currency: str = Field(min_length=3, max_length=3, pattern=_CURRENCY.pattern)
    total: str = Field(min_length=1, max_length=40)
    paid: str | None = Field(default=None, min_length=1, max_length=40)
    given_back: str | None = Field(default=None, min_length=1, max_length=40)
    due: str | None = Field(default=None, min_length=1, max_length=40)

    @field_validator("subtotal", "discount", "total", "paid", "given_back", "due", mode="before")
    @classmethod
    def _amounts(cls, value):
        if value is None:
            return None
        return _decimal_text(value)


class Link(ServiceModel):
    """One link line: a label and an https address of at most 500 characters."""

    label: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=500)

    @field_validator("url")
    @classmethod
    def _https(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("a link must start with https://")
        if any(char.isspace() for char in value):
            raise ValueError("a link must hold no spaces")
        return value


ReferenceLine = Annotated[str, Field(min_length=1, max_length=500)]


class DocumentModel(ServiceModel):
    """One document: general blocks that every plugin reuses.

    Amounts, quantities and rates are exact decimal text; dates are dates.
    The company lives in the branding, never here.
    """

    kind: str = Field(min_length=1, max_length=40, pattern=_KIND.pattern)
    template: str = Field(min_length=1, max_length=40, pattern=_TEMPLATE.pattern)
    title: str = Field(min_length=1, max_length=100)
    number: str = Field(min_length=1, max_length=30, pattern=_NUMBER.pattern)
    date: dt.date
    currency: str = Field(min_length=3, max_length=3, pattern=_CURRENCY.pattern)
    file_word: str = Field(min_length=1, max_length=40, pattern=_FILE_WORD.pattern)
    mark: str | None = Field(default=None, min_length=1, max_length=24)
    parties: list[Party] = Field(default_factory=list, max_length=3)
    references: list[ReferenceLine] = Field(min_length=1, max_length=6)
    terms: str | None = Field(default=None, min_length=1, max_length=500)
    currency_line: bool = False
    lines: list[PricedLine] | None = None
    table: Table | None = None
    money: MoneyBlock | None = None
    link: Link | None = None
    closing: bool = True


def party_data(model: DocumentModel) -> list[dict]:
    """The parties as plain data for a read's data: label, name, email, city,
    and the address or null."""
    out = []
    for party in model.parties:
        address = None
        if party.address is not None:
            address = {
                "line1": party.address.line1,
                "line2": party.address.line2,
                "city": party.address.city,
                "postcode": party.address.postcode,
                "country": party.address.country,
            }
        out.append(
            {
                "label": party.label,
                "name": party.name,
                "email": party.email,
                "city": party.city,
                "address": address,
            }
        )
    return out
