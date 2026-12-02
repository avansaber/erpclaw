"""The invoice and quote PDFs through the documents hub.

With no connection, each call renders with the stored dict's company name and
profile and no logo: the same bytes as the hub with that branding.
"""
from __future__ import annotations

from erpclaw_core.documents import Branding, DocumentModel, branding_from_dict, font_sha256
from erpclaw_core.documents import model_text as hub_model_text
from erpclaw_core.documents import render_pdf as hub_render_pdf

INVOICE_TEMPLATE = "invoice-pdf/1"
ESTIMATE_TEMPLATE = "estimate-pdf/1"

__all__ = ["INVOICE_TEMPLATE", "ESTIMATE_TEMPLATE", "font_sha256", "model_text", "render_invoice_pdf",
           "render_estimate_pdf"]


def _hub(model: dict) -> tuple[DocumentModel, Branding]:
    """The hub model of a stored dict, and the branding of its company name and profile."""
    from .documents import to_document_model

    return (to_document_model(model),
            branding_from_dict(model["company_name"], model.get("profile") or {}))


def model_text(model: dict) -> str:
    """The stored dict as the hub's canonical text, with its company and no logo."""
    return hub_model_text(*_hub(model))


def render_invoice_pdf(model: dict) -> tuple[bytes, dict]:
    """An invoice's or credit note's PDF bytes and render inputs from its stored dict."""
    return hub_render_pdf(*_hub(model))


def render_estimate_pdf(model: dict) -> tuple[bytes, dict]:
    """A quote's PDF bytes and render inputs from its stored dict."""
    return hub_render_pdf(*_hub(model))
