"""The document models for the hub: one read service per declared document.

Each service takes a number and returns the hub model for it. An unknown
number, or a number of another kind, refuses `document_unknown`.
"""
from __future__ import annotations

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.documents import DocumentModel


class DocumentNumber(ServiceModel):
    number: str


def _model(ctx: Ctx, number: str, kind: str) -> dict:
    """The hub model of one document of this kind, as plain data."""
    from . import documents as docs

    read = docs.get_estimate_model if kind == "estimate" else docs.get_invoice_model
    unknown = Refusal(f"I can't find document '{number.strip()}'.", "document_unknown")
    try:
        data = read(ctx, number)
    except Refusal as refusal:
        if refusal.code in ("invoice_unknown", "estimate_unknown"):
            raise unknown from None
        raise
    if data["kind"] != kind:
        raise unknown
    return docs.to_document_model(data).model_dump(mode="json")


def invoice_model_fn(ctx: Ctx, inp: DocumentNumber) -> dict:
    return _model(ctx, inp.number, "invoice")


def credit_note_model_fn(ctx: Ctx, inp: DocumentNumber) -> dict:
    return _model(ctx, inp.number, "credit_note")


def estimate_model_fn(ctx: Ctx, inp: DocumentNumber) -> dict:
    return _model(ctx, inp.number, "estimate")


INVOICE_MODEL = Service("invoice_model", "read", DocumentNumber, DocumentModel, invoice_model_fn)
CREDIT_NOTE_MODEL = Service("credit_note_model", "read", DocumentNumber, DocumentModel,
                            credit_note_model_fn)
ESTIMATE_MODEL = Service("estimate_model", "read", DocumentNumber, DocumentModel, estimate_model_fn)
