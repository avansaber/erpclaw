"""No-money scenarios for the sales attachment actions: attach, remove and email a quote queue rows
and files, and post nothing."""
from __future__ import annotations

from sqlalchemy import select


def _submitted_invoice_number(engine) -> tuple[str, str]:
    from erpclaw_sales import tables as t

    with engine.connect() as conn:
        row = conn.execute(select(t.invoice.c.id, t.invoice.c.number).where(
            t.invoice.c.status.in_(("submitted", "partly_paid", "paid"))).order_by(
            t.invoice.c.number).limit(1)).mappings().one()
    return row["id"], row["number"]


def _hold(engine, name: str, data: bytes):
    from erpclaw_core import uploads
    from erpclaw_core.common import company_ctx

    with engine.begin() as conn:
        return uploads.hold(company_ctx(conn), "owner", name, data)


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def attach_files(request, engine):
    from file_samples import PDF

    _, number = _submitted_invoice_number(engine)
    _hold(engine, "contract.pdf", PDF)
    return ({"document": number}, f"Attach contract.pdf to {number}.")


def remove_attachment(request, engine):
    from erpclaw_core import attachments
    from erpclaw_core.common import company_ctx

    from file_samples import PDF

    inv_id, number = _submitted_invoice_number(engine)
    held = _hold(engine, "contract.pdf", PDF)
    with engine.begin() as conn:
        attachments.attach(company_ctx(conn), person="owner", voucher_type="sales_invoice",
                           voucher_id=inv_id, upload_ids=[held["id"]])
    return ({"document": number, "file": "contract.pdf"}, f"Remove contract.pdf from {number}.")


def email_estimate(request, engine):
    out = _run(engine, "create_estimate",
               {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    return ({"estimate": out.data["number"]}, f"Email {out.data['number']} to Hooli.")


NO_MONEY_SCENARIOS = {
    "attach_files": attach_files,
    "remove_attachment": remove_attachment,
    "email_estimate": email_estimate,
}
