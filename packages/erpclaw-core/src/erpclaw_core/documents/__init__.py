"""The documents hub: one model, its text, HTML and PDF forms, and the branding."""
from .branding import Branding, branding, branding_from_dict
from .model import (
    DOCUMENT_MODEL,
    Address,
    DocumentModel,
    Link,
    MoneyBlock,
    Party,
    PricedLine,
    Table,
    TableColumn,
    TaxRow,
    party_data,
)
from .pdf import FONT_PATH, font_sha256, model_text, pdf_name, render_pdf
from .registry import pdf_url
from .short import render_html, render_text

__all__ = [
    "DOCUMENT_MODEL",
    "Address",
    "Branding",
    "DocumentModel",
    "Link",
    "MoneyBlock",
    "Party",
    "PricedLine",
    "Table",
    "TableColumn",
    "TaxRow",
    "branding",
    "branding_from_dict",
    "render_text",
    "render_html",
    "render_pdf",
    "pdf_name",
    "pdf_url",
    "model_text",
    "party_data",
    "FONT_PATH",
    "font_sha256",
]
