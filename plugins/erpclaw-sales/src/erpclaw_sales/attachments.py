"""Files on sales documents: attach, remove, list.

One row for each link from a file to a document, with the bytes shared by
hash; files marked "copy to invoice" follow a quote conversion; the mail
includes the document's files by default. The core store, the holding
uploads and the mail parts are the core's (`erpclaw_core.attachments`,
`erpclaw_core.uploads`). Deviations: types by content, the email card includes
the document's files by default, a file never leaves the books, an upload is
held 24 hours outside the books until a card attaches it.

The model never sends an upload id:
`attach_files` takes the document and, optionally, the file names as the owner
said them; the engine picks this person's held uploads (not expired) by those
names, or all of them (at most 5) when no name is given, and the card lists
each file. An unknown name refuses `upload_unknown` with the held names as
choices. Limits: 10 files a document, 10 MB a mail.
"""
from __future__ import annotations

from dataclasses import dataclass

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import attachments as core_attachments
from erpclaw_core import uploads as core_uploads
from erpclaw_core import models as m
from erpclaw_core import outbox
from erpclaw_core.common import Ctx, Refusal, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.dates import display_day
from erpclaw_core.plugins import call_service

from . import recurring as rec
from . import service as s
from . import stock_sales as ss
from . import tables as t

MAX_MAIL_BYTES = 10 * 1024 * 1024  # 10 MB of files in one mail
MAX_PER_CARD = 5  # at most 5 files on one attach card

TYPE_SHORT = {"application/pdf": "PDF", "image/png": "PNG", "image/jpeg": "JPEG"}

KINDS = {"sales_invoice": "invoice", "sales_estimate": "quote", "sales_recurring": "schedule",
         "sales_order": "sales order", "sales_delivery": "delivery note"}


def fmt_size(size: int) -> str:
    """A file size as the owner reads it: exact bytes below 1 KB, else KB or MB."""
    if size < 1024:
        return f"{size} bytes"
    if size < 1024 * 1024:
        return f"{size / 1024:g} KB"
    return f"{size / (1024 * 1024):g} MB"


def short_type(media_type: str) -> str:
    """A stored media type as the owner reads it: PDF, PNG or JPEG."""
    return TYPE_SHORT.get(media_type, media_type)


def file_text(name: str, size: int, media_type: str) -> str:
    """One file as a card lists it: `contract.pdf (240 KB, PDF)`."""
    return f"{name} ({fmt_size(size)}, {short_type(media_type)})"


@dataclass
class Document:
    """A sales document that may carry files: its voucher type, id, number and kind word."""
    voucher_type: str
    id: str
    number: str
    kind: str


def _get_estimate(ctx: Ctx, said: str, *, by_row_id: bool = False) -> dict:
    """The quote through the sales_quotes service (estimate_unknown passes through). `by_row_id` is for a
    stored file row's voucher id, never for the owner's words."""
    return call_service(ctx, "sales", "sales_quotes.get_estimate", {"estimate_id": said, "by_row_id": by_row_id})


def _invoice_rows(ctx: Ctx) -> list:
    return [dict(r) for r in ctx.conn.execute(select(s.t.invoice.c.id, s.t.invoice.c.number).where(
        s.t.invoice.c.company_id == ctx.company_id)).mappings()]


def _schedule_rows(ctx: Ctx) -> list:
    return [dict(r) for r in ctx.conn.execute(select(rec.recurring.c.id, rec.recurring.c.number).where(
        rec.recurring.c.company_id == ctx.company_id)).mappings()]


def _direct_hits(rows: list, said: str, voucher_type: str, kind: str) -> list[Document]:
    """Exact matches, else every tail match: the finders' rule, with every same-kind tail kept."""
    want = said.strip().upper()
    for r in rows:
        if r["number"].upper() == want:
            return [Document(voucher_type, r["id"], r["number"], kind)]
    stripped = said.strip()
    if stripped.isdigit():
        suffix = f"-{int(stripped):05d}"
        return [Document(voucher_type, r["id"], r["number"], kind)
                for r in sorted(rows, key=lambda r: r["number"]) if r["number"].endswith(suffix)]
    return []


def _choices(numbers: list[str]) -> list[dict]:
    return [{"label": n, "ref": {"document": n}} for n in numbers]


def _refusal_with_choices(message: str, code: str, numbers: list[str]) -> Refusal:
    """A document refusal whose choices pick the number back into this action's `document` field."""
    numbers = sorted(set(numbers))
    return Refusal(message, code, options=numbers, field="document", choices=_choices(numbers))


def _gather(ctx: Ctx, said: str) -> tuple[list[Document], list[str]]:
    """Every invoice, quote and schedule matching an unprefixed number, exact or by tail, with the estimate
    numbers the quotes service names (its finder lists them; invoices and schedules are read here)."""
    found = _direct_hits(_invoice_rows(ctx), said, "sales_invoice", "invoice")
    found += _direct_hits(_schedule_rows(ctx), said, "sales_recurring", "schedule")
    try:
        est = _get_estimate(ctx, said)
    except Refusal as exc:
        if exc.code not in ("estimate_unknown", "estimate_ambiguous"):
            raise
        options = list(exc.options or [])
        if exc.code == "estimate_ambiguous":
            for number in options:
                row = _get_estimate(ctx, number)
                found.append(Document("sales_estimate", row["id"], row["number"], "quote"))
        return found, options
    found.append(Document("sales_estimate", est["id"], est["number"], "quote"))
    return found, []


def find_delivery(ctx: Ctx, said: str) -> dict:
    """The delivery by its number, exact or (for a bare number) by tail: unknown refuses with the number."""
    want = said.strip().upper()
    rows = [dict(r) for r in ctx.conn.execute(select(t.delivery).where(
        t.delivery.c.company_id == ctx.company_id)).mappings()]
    for r in rows:
        if r["number"].upper() == want:
            return r
    stripped = said.strip()
    if stripped.isdigit():
        suffix = f"-{int(stripped):05d}"
        hits = [r for r in rows if r["number"].endswith(suffix)]
        if len(hits) == 1:
            return hits[0]
    raise Refusal(f"No delivery note {said} in these books.", "delivery_unknown")


def resolve_document(ctx: Ctx, said: str) -> Document:
    """The document by its number: routed by its INV/EST/REC/SO/DN prefix to that kind's finder (whose refusal,
    with its choices pointed at `document`, passes through), else the unique match across invoices, quotes and
    schedules. Orders and deliveries match by their prefix only: a bare number matches what it matched before."""
    text = said.strip().upper()
    if text.startswith("INV"):
        try:
            inv = s.find_invoice(ctx, said)
        except Refusal as exc:
            numbers = list(exc.options or []) or sorted(r["number"] for r in _invoice_rows(ctx))
            raise _refusal_with_choices(exc.message, exc.code, numbers) from None
        return Document("sales_invoice", inv["id"], inv["number"], "invoice")
    if text.startswith("EST"):
        try:
            est = _get_estimate(ctx, said)
        except Refusal as exc:
            raise _refusal_with_choices(exc.message, exc.code, list(exc.options or [])) from None
        return Document("sales_estimate", est["id"], est["number"], "quote")
    if text.startswith("REC"):
        try:
            sched = rec.find_recurring(ctx, said)
        except Refusal as exc:
            raise _refusal_with_choices(exc.message, exc.code, list(exc.options or [])) from None
        return Document("sales_recurring", sched["id"], sched["number"], "schedule")
    if text.startswith("SO"):
        order = ss.find_order(ctx, said)
        return Document("sales_order", order["id"], order["number"], "sales order")
    if text.startswith("DN"):
        found = find_delivery(ctx, said)
        return Document("sales_delivery", found["id"], found["number"], "delivery note")
    found, est_options = _gather(ctx, said)
    if len(found) == 1:
        return found[0]
    if not found:
        numbers = ([r["number"] for r in _invoice_rows(ctx)] + [r["number"] for r in _schedule_rows(ctx)]
                   + est_options)
        raise _refusal_with_choices(f"I can't find an invoice, quote or schedule '{said}'.",
                                    "invoice_unknown", numbers)
    numbers = sorted(d.number for d in found)
    raise _refusal_with_choices(f"More than one document ends in {said}: {', '.join(numbers)}. Which one?",
                                "invoice_unknown", numbers)


def refuse_if_order_cancelled(number: str, status: str) -> None:
    """Refuse a new file on a cancelled sales order, in the words of a cancelled invoice."""
    if status == "cancelled":
        raise Refusal(f"Sales order {number} is cancelled, so no file can be attached to it; "
                      "nothing was changed.", "document_cancelled")


def check_attachable(ctx: Ctx, doc: Document) -> None:
    """Refuse a new file on a cancelled document: a cancelled invoice, a lost quote, a cancelled order."""
    if doc.voucher_type == "sales_invoice":
        row = dict(ctx.conn.execute(select(s.t.invoice).where(
            s.t.invoice.c.company_id == ctx.company_id, s.t.invoice.c.id == doc.id)).mappings().one())
        if row["status"] == "cancelled":
            raise Refusal(f"Invoice {doc.number} is cancelled, so no file can be attached to it; "
                          "nothing was changed.", "document_cancelled")
    elif doc.voucher_type == "sales_estimate":
        est = _get_estimate(ctx, doc.number)
        if est["status"] == "lost":
            raise Refusal(f"Quote {doc.number} is lost, so no file can be attached to it; "
                          "nothing was changed.", "document_cancelled")
    elif doc.voucher_type == "sales_order":
        row = dict(ctx.conn.execute(select(t.order).where(
            t.order.c.company_id == ctx.company_id, t.order.c.id == doc.id)).mappings().one())
        refuse_if_order_cancelled(doc.number, row["status"])


def _expired_names(ctx: Ctx, person: str, names: list[str] | None) -> list[str]:
    """The person's expired uploads with these names (or any, when no name is given)."""
    q = select(m.upload.c.name).where(m.upload.c.company_id == ctx.company_id,
                                      m.upload.c.person == person,
                                      m.upload.c.expires_at <= now())
    if names:
        q = q.where(m.upload.c.name.in_(names))
    return sorted(set(ctx.conn.execute(q).scalars().all()))


def resolve_uploads(ctx: Ctx, person: str, names: list[str] | None, number: str) -> tuple[list[dict], bool]:
    """The person's held uploads for the names (or all a document can carry, oldest first, when no name is given):
    an unknown name refuses `upload_unknown` with the held names as choices; a named upload past its 24 hours, or
    nothing held but expired uploads, refuses `upload_expired`; a named file a document cannot carry refuses
    `file_type_refused`. Returns the picks and whether more are held than the card's 5."""
    held = core_uploads.held(ctx, person)
    if not names:
        held = [u for u in held if core_attachments.carriable(u["media_type"])]
        if not held:
            if _expired_names(ctx, person, None):
                raise Refusal("The upload expired after 24 hours. Upload the file again; nothing was changed.",
                              "upload_expired")
            raise Refusal("No file is held for you. Upload the file first; nothing was changed.",
                          "upload_unknown")
        return held[:MAX_PER_CARD], len(held) > MAX_PER_CARD
    by_name: dict[str, list[dict]] = {}
    for row in held:
        by_name.setdefault(row["name"], []).append(row)
    missing = [n for n in dict.fromkeys(names) if n not in by_name]
    if missing:
        if _expired_names(ctx, person, missing):
            raise Refusal("The upload expired after 24 hours. Upload the file again; nothing was changed.",
                          "upload_expired")
        held_names = sorted(by_name)
        raise Refusal("No held upload has that name. Upload the file first; nothing was changed.",
                      "upload_unknown", options=held_names, field="files",
                      choices=[{"label": n, "ref": {"document": number, "files": [n]}} for n in held_names])
    picked, seen = [], set()
    for n in dict.fromkeys(names):
        for row in by_name[n]:
            core_attachments.check_carriable(row["name"], row["media_type"])
            if row["id"] not in seen:
                seen.add(row["id"])
                picked.append(row)
    return picked, False


def _over_size(size: int) -> str:
    """A size over the 10 MB a mail holds as the owner reads it: never "10 MB" when it is over (then the size in
    MB to 7 places, trailing zeros taken off)."""
    text = fmt_size(size)
    if text == "10 MB" and size > MAX_MAIL_BYTES:
        text = f"{size / (1024 * 1024):.7f}".rstrip("0").rstrip(".") + " MB"
    return text


def check_mail_size(files: list[dict], where: str, pdf: dict | None = None) -> int:
    """The files' bytes together, refusing over 10 MB with their names before anything is approved. With the
    mail's PDF (its `name` and `size`, as `sales_documents.render_pdf` returns them), its bytes count too and the
    refusal names it as one more entry; the return stays the owner files' total."""
    total = sum(f["size"] for f in files)
    with_pdf = total + (pdf["size"] if pdf is not None else 0)
    if with_pdf > MAX_MAIL_BYTES:
        each = ", ".join(f"{f['name']} ({fmt_size(f['size'])})" for f in files)
        if pdf is None:
            raise Refusal(f"{where}: the {len(files)} files are {fmt_size(total)} together, over the 10 MB a mail "
                          f"holds: {each}. Send without the files, or remove one first; nothing was changed.",
                          "attachments_too_large")
        if len(files) == 1:
            only = files[0]
            raise Refusal(f"{where}: the file is {fmt_size(total)}, {_over_size(with_pdf)} with the PDF, over the "
                          f"10 MB a mail holds: {only['name']} ({fmt_size(only['size'])}), "
                          f"{pdf['name']} ({fmt_size(pdf['size'])}). "
                          f"Send without the file, or remove it first; nothing was changed.",
                          "attachments_too_large")
        raise Refusal(f"{where}: the {len(files)} files are {fmt_size(total)} together, "
                      f"{fmt_size(with_pdf)} with the PDF, over the 10 MB a mail holds: "
                      f"{each}, {pdf['name']} ({fmt_size(pdf['size'])}). "
                      f"Send without the files, or remove one first; nothing was changed.",
                      "attachments_too_large")
    return total


def files_snapshot(files: list[dict]) -> tuple:
    """The card's approved files for its commit: each file's id, name and approved sha256."""
    return tuple((f["file_id"], f["name"], f["sha256"]) for f in files)


def snapshot_attachments(snapshot: tuple) -> tuple:
    """The snapshot as the outbox takes it: each file with its approved sha256."""
    return tuple(outbox.Attachment(file_id=fid, name=name, sha256=sha) for fid, name, sha in snapshot)


def copy_files(ctx: Ctx, *, person: str, rows: list[dict], to_type: str, to_id: str,
               operation_key: str | None) -> list[dict]:
    """Copy live files onto a new document (a conversion, a recurring run): through core, which owns the
    attachment table; the new rows never follow a further conversion."""
    return core_attachments.copy_files(ctx, person=person, rows=rows, to_type=to_type, to_id=to_id,
                                       operation_key=operation_key)


def document_label(doc: Document) -> str:
    """The document as a card names it: `invoice INV-2026-00007`."""
    return f"{doc.kind} {doc.number}"


def _filled_copy(sh: Shown, sent: bool | None, resolved: bool) -> None:
    if sent is None:
        sh.filled("copy_to_invoice", "yes" if resolved else "no", "standard",
                  f"{'Yes' if resolved else 'No'}: you did not send copy_to_invoice, so "
                  f"{'the files follow a conversion' if resolved else 'they stay with this document'}.")


# ---------- attach_files ----------
class AttachFiles(Input):
    document: str = Field(description="The invoice, quote, schedule, sales order or delivery note number, "
                                      "e.g. INV-2026-00007.",
                          max_length=30)
    files: list[str] | None = Field(
        default=None, max_length=5,
        description="The file names as the owner said them. Leave out to attach every held file (at most 5).")
    copy_to_invoice: bool | None = Field(
        default=None,
        description="For a quote: its files follow a conversion. Leave out: yes for a quote.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Attaching files posts nothing to the books."""
        return True


def _attach_plan(ctx: Ctx, inp: AttachFiles) -> tuple[Document, list[dict], bool, bool]:
    """The document, the held uploads the card attaches, whether more are held, and the conversion flag."""
    doc = resolve_document(ctx, inp.document)
    check_attachable(ctx, doc)
    uploads, more = resolve_uploads(ctx, ctx.actor, inp.files, doc.number)
    kept = core_attachments.files_for(ctx, doc.voucher_type, doc.id)
    if len(kept) + len(uploads) > core_attachments.MAX_PER_DOCUMENT:
        raise Refusal("A document holds at most 10 files. Remove one first; nothing was changed.",
                      "too_many_files")
    kept_sha = {f["sha256"] for f in kept}
    if any(u["sha256"] in kept_sha for u in uploads):
        raise Refusal("That file is already attached to this document; nothing was changed.",
                      "already_attached")
    if len({u["sha256"] for u in uploads}) != len(uploads):
        raise Refusal("Two of the files are the same file. Attach it once; nothing was changed.",
                      "already_attached")
    copy = inp.copy_to_invoice if inp.copy_to_invoice is not None else doc.voucher_type == "sales_estimate"
    return doc, uploads, more, copy


def preview_attach(ctx: Ctx, inp: AttachFiles) -> Preview:
    doc, uploads, more, copy = _attach_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Document", f"{doc.kind[:1].upper()}{doc.kind[1:]} {doc.number}")
    for u in uploads:
        sh.line("File", file_text(u["name"], u["size"], u["media_type"]))
    if doc.voucher_type == "sales_estimate":
        sh.line("Follow a conversion", "Yes" if copy else "No")
        _filled_copy(sh, inp.copy_to_invoice, copy)
    if more:
        sh.warning("More files are held than this card attaches; attach the rest with another card.")
    sh.book("Nothing is posted.")
    n = len(uploads)
    sh.title(f"Attach {n} file{'s' if n != 1 else ''} to {document_label(doc)}")
    ctx.extra["sales_attach_uploads"] = [u["id"] for u in uploads]
    token = state_token(doc.voucher_type, doc.id, doc.number, copy,
                   *[(u["id"], u["name"], u["size"], u["sha256"]) for u in uploads])
    return Preview(sh.card(), token)


def read_set_attach(ctx: Ctx, inp: AttachFiles) -> list[tuple[str, str]]:
    doc, uploads, _, _ = _attach_plan(ctx, inp)
    rows = [("company", ctx.company_id), (doc.voucher_type, doc.id)]
    rows.extend(("attachment", f["id"]) for f in core_attachments.files_for(ctx, doc.voucher_type, doc.id))
    rows.extend(("upload", u["id"]) for u in uploads)
    return rows


def _attached_result(doc: Document, names: list[str]) -> Result:
    n = len(names)
    text = f"Attached {n} file{'s' if n != 1 else ''} to {document_label(doc)}: {', '.join(names)}."
    return Result(text, {"number": doc.number, "files": list(names)})


def commit_attach(ctx: Ctx, inp: AttachFiles, key: str) -> Result:
    doc = resolve_document(ctx, inp.document)
    check_attachable(ctx, doc)
    copy = inp.copy_to_invoice if inp.copy_to_invoice is not None else doc.voucher_type == "sales_estimate"
    ids = list(ctx.extra.get("sales_attach_uploads") or [])
    if not ids:  # the card's files are gone: resolve again so the refusal names the cause
        uploads, _ = resolve_uploads(ctx, ctx.actor, inp.files, doc.number)
        ids = [u["id"] for u in uploads]
    fresh = core_attachments.attach(ctx, person=ctx.actor, voucher_type=doc.voucher_type, voucher_id=doc.id,
                                    upload_ids=ids, copy_to_invoice=copy, operation_key=key)
    return _attached_result(doc, [f["name"] for f in fresh])


def attach_by_key(ctx: Ctx, key: str) -> Result | None:
    rows = [dict(r) for r in ctx.conn.execute(select(m.attachment).where(
        m.attachment.c.company_id == ctx.company_id, m.attachment.c.operation_key == key,
        m.attachment.c.removed_at.is_(None))).mappings()]
    if not rows:
        return None
    kinds = {(r["voucher_type"], r["voucher_id"]) for r in rows}
    if len(kinds) != 1:
        return None
    voucher_type, voucher_id = kinds.pop()
    number: str | None = None
    if voucher_type == "sales_invoice":
        number = ctx.conn.execute(select(s.t.invoice.c.number).where(
            s.t.invoice.c.company_id == ctx.company_id, s.t.invoice.c.id == voucher_id)).scalar_one_or_none()
    elif voucher_type == "sales_recurring":
        number = ctx.conn.execute(select(rec.recurring.c.number).where(
            rec.recurring.c.company_id == ctx.company_id, rec.recurring.c.id == voucher_id)).scalar_one_or_none()
    elif voucher_type == "sales_order":
        number = ctx.conn.execute(select(t.order.c.number).where(
            t.order.c.company_id == ctx.company_id, t.order.c.id == voucher_id)).scalar_one_or_none()
    elif voucher_type == "sales_delivery":
        number = ctx.conn.execute(select(t.delivery.c.number).where(
            t.delivery.c.company_id == ctx.company_id, t.delivery.c.id == voucher_id)).scalar_one_or_none()
    else:
        try:
            number = _get_estimate(ctx, voucher_id, by_row_id=True)["number"]
        except Refusal:
            number = None
    if number is None:
        return None
    doc = Document(voucher_type, voucher_id, number, KINDS[voucher_type])
    return _attached_result(doc, sorted(r["name"] for r in rows))


ATTACH_CONTRACT = WriteContract(
    "attach_files", "sales", "write",
    "Attach held files to an invoice, quote or schedule.",
    AttachFiles, preview=preview_attach, commit=commit_attach,
    find_by_operation_key=attach_by_key, read_set=read_set_attach,
    amounts=(), moves_money=False, policy_class="routine",
    no_date_reason={"en": "Attaching files posts nothing to the books."})


# ---------- remove_attachment ----------
class RemoveAttachment(Input):
    document: str = Field(description="The invoice, quote, schedule, sales order or delivery note number, "
                                      "e.g. INV-2026-00007.",
                          max_length=30)
    file: str = Field(description="The file name as the owner said it.", max_length=200)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Removing a file posts nothing to the books."""
        return True


def _remove_plan(ctx: Ctx, inp: RemoveAttachment) -> tuple[Document, dict]:
    """The document and its one file with that name; none, or several files under one name, refuses with the
    kept names as choices."""
    doc = resolve_document(ctx, inp.document)
    kept = core_attachments.files_for(ctx, doc.voucher_type, doc.id)
    matches = [f for f in kept if f["name"] == inp.file]
    if len(matches) != 1:
        names = sorted({f["name"] for f in kept})
        raise Refusal("That document has no file with that name; nothing was changed.", "attachment_unknown",
                      options=names, field="file",
                      choices=[{"label": n, "ref": {"document": doc.number, "file": n}} for n in names])
    return doc, matches[0]


def preview_remove(ctx: Ctx, inp: RemoveAttachment) -> Preview:
    doc, kept = _remove_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Document", f"{doc.kind[:1].upper()}{doc.kind[1:]} {doc.number}")
    sh.line("File", file_text(kept["name"], kept["size"], kept["media_type"]))
    sh.line("Sent mails", "Mails already sent keep their copy.")
    sh.book("Nothing is posted.")
    sh.title(f"Remove a file from {document_label(doc)}")
    token = state_token(doc.voucher_type, doc.id, doc.number, kept["id"], kept["file_id"], kept["sha256"])
    return Preview(sh.card(), token)


def read_set_remove(ctx: Ctx, inp: RemoveAttachment) -> list[tuple[str, str]]:
    doc, kept = _remove_plan(ctx, inp)
    rows = [("company", ctx.company_id), (doc.voucher_type, doc.id)]
    rows.extend(("attachment", f["id"]) for f in core_attachments.files_for(ctx, doc.voucher_type, doc.id))
    return rows


def _removed_result(doc: Document, name: str) -> Result:
    return Result(f"Removed {name} from {document_label(doc)}. Mails already sent keep their copy.",
                  {"number": doc.number, "file": name})


def commit_remove(ctx: Ctx, inp: RemoveAttachment, key: str) -> Result:
    doc = resolve_document(ctx, inp.document)
    gone = core_attachments.remove(ctx, person=ctx.actor, voucher_type=doc.voucher_type, voucher_id=doc.id,
                                   name=inp.file, operation_key=key)
    return _removed_result(doc, gone["name"])


def remove_by_key(ctx: Ctx, key: str) -> Result | None:
    """A removal's own result from its hidden row: the commit and the read-back say the same."""
    row = ctx.conn.execute(select(m.attachment).where(
        m.attachment.c.company_id == ctx.company_id, m.attachment.c.removed_operation_key == key,
        m.attachment.c.removed_at.is_not(None))).mappings().first()
    if row is None:
        return None
    row = dict(row)
    number: str | None = None
    if row["voucher_type"] == "sales_invoice":
        number = ctx.conn.execute(select(s.t.invoice.c.number).where(
            s.t.invoice.c.company_id == ctx.company_id, s.t.invoice.c.id == row["voucher_id"])).scalar_one_or_none()
    elif row["voucher_type"] == "sales_recurring":
        number = ctx.conn.execute(select(rec.recurring.c.number).where(
            rec.recurring.c.company_id == ctx.company_id, rec.recurring.c.id == row["voucher_id"]
        )).scalar_one_or_none()
    elif row["voucher_type"] == "sales_order":
        number = ctx.conn.execute(select(t.order.c.number).where(
            t.order.c.company_id == ctx.company_id, t.order.c.id == row["voucher_id"])).scalar_one_or_none()
    elif row["voucher_type"] == "sales_delivery":
        number = ctx.conn.execute(select(t.delivery.c.number).where(
            t.delivery.c.company_id == ctx.company_id, t.delivery.c.id == row["voucher_id"])).scalar_one_or_none()
    else:
        try:
            number = _get_estimate(ctx, row["voucher_id"], by_row_id=True)["number"]
        except Refusal:
            number = None
    if number is None:
        return None
    return _removed_result(Document(row["voucher_type"], row["voucher_id"], number, KINDS[row["voucher_type"]]),
                           row["name"])


REMOVE_CONTRACT = WriteContract(
    "remove_attachment", "sales", "write",
    "Remove a file from an invoice, quote or schedule. Mails already sent keep their copy.",
    RemoveAttachment, preview=preview_remove, commit=commit_remove,
    find_by_operation_key=remove_by_key, read_set=read_set_remove,
    amounts=(), moves_money=False, policy_class="deletion",
    no_date_reason={"en": "Removing a file posts nothing to the books."})


# ---------- list_attachments ----------
class ListAttachments(Input):
    document: str = Field(description="The invoice, quote, schedule, sales order or delivery note number, "
                                      "e.g. INV-2026-00007.",
                          max_length=30)


def _sent_mails(ctx: Ctx, file_id: str) -> list[dict]:
    """The mails that sent this stored file, oldest first: who, what and whether it went out."""
    rows = ctx.conn.execute(
        select(m.outbox.c.recipient, m.outbox.c.subject, m.outbox.c.status, m.outbox.c.created_at)
        .join(m.outbox_attachment, m.outbox_attachment.c.outbox_id == m.outbox.c.id)
        .where(m.outbox_attachment.c.company_id == ctx.company_id,
               m.outbox_attachment.c.file_id == file_id)
        .order_by(m.outbox.c.created_at, m.outbox.c.id)).mappings().all()
    return [{"to": r["recipient"], "subject": r["subject"], "status": r["status"]} for r in rows]




def run_list(ctx: Ctx, inp: ListAttachments) -> Result:
    doc = resolve_document(ctx, inp.document)
    kept = core_attachments.files_for(ctx, doc.voucher_type, doc.id)
    if not kept:
        return Result(f"{doc.kind[:1].upper()}{doc.kind[1:]} {doc.number} has no files.",
                      {"number": doc.number, "kind": doc.kind, "count": 0, "files": []})
    data_files = []
    lines = [f"Files on {document_label(doc)}:"]
    for f in kept:
        mails = _sent_mails(ctx, f["file_id"])
        data_files.append({"name": f["name"], "media_type": f["media_type"], "size": f["size"],
                           "added_by": f["added_by"], "created_at": f["created_at"].isoformat(),
                           "mails": mails})
        line = (f"{f['name']} ({fmt_size(f['size'])}, {short_type(f['media_type'])}), attached by "
                f"{f['added_by']}, {display_day(f['created_at'])}")
        for words, failed in (("sent with ", False), ("not sent: ", True)):
            named = [f"{m['subject']} to {m['to']} ({m['status']})" for m in mails
                     if (m["status"] == "failed") is failed]
            if named:
                line += "; " + words + "; ".join(named)
        lines.append(line)
    return Result("\n".join(lines), {"number": doc.number, "kind": doc.kind, "count": len(kept),
                                     "files": data_files})


LIST_CONTRACT = Contract(
    "list_attachments", "sales", "read",
    "List the files on an invoice, quote or schedule, with who attached them and the mails that sent them.",
    ListAttachments, run=run_list, amounts=())


CONTRACTS = [ATTACH_CONTRACT, REMOVE_CONTRACT, LIST_CONTRACT]

DECLARES = {"attachment_types": ["sales_order", "sales_delivery"]}
