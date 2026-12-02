"""Numbered documents by their series.

The registry finds numbered documents only: the series is the text before the
first dash of the number, in capitals, and the one declaration on that series
among the plugins on in these books gives the model service. A label is a
named read of its plugin, not a declared document.

The sales documents plugin declares three documents: the invoice (INV), the
credit note (CN) and the estimate (EST).
Each later document is a declaration and a model in its own plugin; the hub
does not change.
"""
from __future__ import annotations

import os

from pydantic import ValidationError

from ..common import Ctx, Refusal
from .branding import branding
from .model import DocumentModel
from .pdf import pdf_name, render_pdf

PUBLIC_URL_ENV = "ERPCLAW_BOOKS_PUBLIC_URL"
PUBLIC_URL_DEFAULT = "http://127.0.0.1:8001"


def pdf_url(number: str) -> str:
    """The page link of a document's PDF: the books server renders it for a
    signed-in person with the read right. The model gets this link, never the
    bytes."""
    base = (os.environ.get(PUBLIC_URL_ENV) or PUBLIC_URL_DEFAULT).rstrip("/")
    return f"{base}/documents/{number}.pdf"


def _unknown(number: str) -> Refusal:
    return Refusal(f"I can't find document '{(number or '').strip()}'.", "document_unknown")


def _model_bad() -> Refusal:
    return Refusal("The document could not be read; nothing was changed.", "document_model_bad")


def resolve(ctx: Ctx, number: str) -> DocumentModel:
    """The hub model of a document number, through the model service its
    series declares, called as the core. An unknown series or number refuses
    `document_unknown`; an answer that is not a document model refuses
    `document_model_bad`, with no owner text in it."""
    from ..plugins import REGISTRY, call_service, enabled_plugins

    series = (number or "").strip().upper().split("-", 1)[0]
    found = [(name, doc.model) for name in sorted(enabled_plugins(ctx.conn))
             if name in REGISTRY.plugins
             for doc in REGISTRY.plugins[name].manifest.documents if doc.series == series]
    if not found:
        raise _unknown(number)
    plugin_name, service = found[0]
    try:
        answer = call_service(ctx, "core", f"{plugin_name}.{service}", {"number": number})
        return DocumentModel.model_validate(answer)
    except ValidationError:
        raise _model_bad() from None
    except Refusal as refusal:
        if refusal.code == "service_output":
            raise _model_bad() from None
        raise


def render_number(ctx: Ctx, number: str) -> tuple[bytes, str]:
    """The PDF bytes and the file name of a document number."""
    model = resolve(ctx, number)
    out, _ = render_pdf(model, branding(ctx))
    return out, pdf_name(model)
