"""Files kept with a document: any document type a loaded plugin declares may carry files.

An approved card attaches a person's held uploads (`uploads`) to its document: the bytes move into the file store
(`files.put`, shared by hash) and one `attachment` row names the file, who added it and when. Removal hides the row;
the bytes stay, and a mail already sent keeps its copy (its `outbox_attachment` row forbids the file's removal).

The sales actions call these functions with their own `Ctx` (same connection, transaction and company): core code,
not another plugin. Attach and remove run in an approved card's commit; `files_for` reads anywhere.
"""
from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from . import files, models as m, uploads
from .common import Ctx, Refusal, new_id, now
from .plugins import attachment_types as declared_types

log = logging.getLogger(__name__)

MAX_PER_DOCUMENT = 10  # 10 files a document


def _gate(voucher_type: str) -> None:
    """Refuse a document type no loaded plugin declares may carry files."""
    if voucher_type not in declared_types():
        raise ValueError(f"voucher_type {voucher_type!r} is not declared by any loaded plugin")


def carriable(media_type: str) -> bool:
    """Whether a document may carry a held file of this type: PDF, PNG or JPEG only."""
    return media_type in files.MEDIA_TYPES


def check_carriable(name: str, media_type: str) -> None:
    """Refuse a held file a document cannot carry, before anything is written."""
    if not carriable(media_type):
        raise Refusal(f"{name} is a CSV file. A document carries PDF, PNG or JPEG files only; nothing was "
                      "changed.", "file_type_refused")


def _live(ctx: Ctx, voucher_type: str, voucher_id: str):
    return select(m.attachment).where(
        m.attachment.c.company_id == ctx.company_id, m.attachment.c.voucher_type == voucher_type,
        m.attachment.c.voucher_id == voucher_id, m.attachment.c.removed_at.is_(None))


def files_for(ctx: Ctx, voucher_type: str, voucher_id: str) -> list[dict]:
    """The document's files still kept, by name: the attachment row with its stored file's type, size and sha256."""
    rows = ctx.conn.execute(
        select(m.attachment, m.file_object.c.media_type, m.file_object.c.size, m.file_object.c.sha256)
        .join(m.file_object, m.file_object.c.id == m.attachment.c.file_id)
        .where(m.attachment.c.company_id == ctx.company_id, m.attachment.c.voucher_type == voucher_type,
               m.attachment.c.voucher_id == voucher_id, m.attachment.c.removed_at.is_(None))
        .order_by(m.attachment.c.name, m.attachment.c.id)).mappings().all()
    return [{"id": r["id"], "name": r["name"], "media_type": r["media_type"], "size": r["size"],
             "sha256": r["sha256"], "file_id": r["file_id"], "copy_to_invoice": r["copy_to_invoice"],
             "added_by": r["added_by"], "created_at": r["created_at"]} for r in rows]


def attach(ctx: Ctx, *, person: str, voucher_type: str, voucher_id: str, upload_ids: list[str],
           copy_to_invoice: bool = False, operation_key: str | None = None) -> list[dict]:
    """Attach held uploads to a document, in an approved card's commit: each upload's bytes are stored for the
    document and get one attachment row, and the upload is consumed. A repeated id attaches once. Refused, changing
    nothing: an unknown or expired upload, an 11th file, a file already kept (a removed one may be attached again),
    a held file a document cannot carry. Returns each new row with its file's type, size and sha256."""
    _gate(voucher_type)
    ids = list(dict.fromkeys(upload_ids))
    if not ids:
        raise Refusal("No held upload has that name. Upload the file first; nothing was changed.", "upload_unknown")
    kept = {r["file_id"] for r in ctx.conn.execute(_live(ctx, voucher_type, voucher_id)).mappings().all()}
    if len(kept) + len(ids) > MAX_PER_DOCUMENT:
        log.warning("too_many_files: a document holds at most %d files", MAX_PER_DOCUMENT)
        raise Refusal("A document holds at most 10 files. Remove one first; nothing was changed.", "too_many_files")

    def attached(sha: str) -> bool:
        dupe = ctx.conn.execute(select(m.file_object.c.id).where(
            m.file_object.c.company_id == ctx.company_id, m.file_object.c.voucher_type == voucher_type,
            m.file_object.c.voucher_id == voucher_id, m.file_object.c.sha256 == sha)).scalar()
        return dupe is not None and dupe in kept

    # Unknown or expired: refused; the card's commit rolls the whole attach back. A file a document cannot carry
    # is refused before anything is written.
    rows = [uploads.read(ctx, uid) for uid in ids]
    for row, _ in rows:
        check_carriable(row["name"], row["media_type"])
    fresh, at = [], now()
    for row, data in rows:
        if attached(row["sha256"]):
            log.warning("already_attached: the file is already kept with the document")
            raise Refusal("That file is already attached to this document; nothing was changed.", "already_attached")
        fid = files.put(ctx, data, row["media_type"], (voucher_type, voucher_id))
        aid = new_id()
        try:
            with ctx.conn.begin_nested():
                ctx.conn.execute(m.attachment.insert().values(
                    id=aid, company_id=ctx.company_id, file_id=fid, voucher_type=voucher_type,
                    voucher_id=voucher_id, name=row["name"], copy_to_invoice=copy_to_invoice, added_by=person,
                    created_at=at, operation_key=operation_key))
        except IntegrityError:  # attached concurrently: the second attach says so
            log.warning("already_attached: the file was attached concurrently")
            raise Refusal("That file is already attached to this document; nothing was changed.",
                          "already_attached") from None
        uploads.consume(ctx, row["id"])
        kept.add(fid)
        fresh.append({"id": aid, "name": row["name"], "media_type": row["media_type"], "size": row["size"],
                      "sha256": row["sha256"], "file_id": fid, "copy_to_invoice": copy_to_invoice,
                      "added_by": person, "created_at": at})
    uploads.prune_expired(ctx)
    return fresh


def copy_files(ctx: Ctx, *, person: str, rows: list[dict], to_type: str, to_id: str,
               operation_key: str | None) -> list[dict]:
    """Copy live files onto a new document (a conversion, a recurring run): new file rows with the bytes shared,
    new attachment rows that do not follow a further conversion. The target is fresh, so no cap applies. A copied
    row never takes the source's removal: its removed columns stay empty."""
    _gate(to_type)
    fresh, at = [], now()
    for f in rows:
        data = files.get(ctx, f["file_id"])
        fid = files.put(ctx, data, f["media_type"], (to_type, to_id))
        aid = new_id()
        ctx.conn.execute(m.attachment.insert().values(
            id=aid, company_id=ctx.company_id, file_id=fid, voucher_type=to_type, voucher_id=to_id,
            name=f["name"], copy_to_invoice=False, added_by=person, created_at=at,
            operation_key=operation_key))
        fresh.append({"id": aid, "name": f["name"], "media_type": f["media_type"], "size": f["size"],
                      "sha256": f["sha256"], "file_id": fid})
    return fresh


def remove(ctx: Ctx, *, person: str, voucher_type: str, voucher_id: str, name: str,
           operation_key: str | None = None) -> dict:
    """Hide one of the document's files, in an approved card's commit: the row keeps who removed it, when, and the
    card's operation key, the bytes stay, and mails already sent keep their copy. One match only: none, or several
    files under one name, refuses with the kept names as choices."""
    _gate(voucher_type)
    kept = files_for(ctx, voucher_type, voucher_id)
    matches = [r for r in kept if r["name"] == name]
    if len(matches) != 1:
        log.warning("attachment_unknown: %d file(s) match the name", len(matches))
        raise Refusal("That document has no file with that name; nothing was changed.", "attachment_unknown",
                      options=sorted({r["name"] for r in kept}))
    at = now()
    ctx.conn.execute(m.attachment.update().where(
        m.attachment.c.id == matches[0]["id"], m.attachment.c.company_id == ctx.company_id).values(
            removed_at=at, removed_by=person, removed_operation_key=operation_key))
    return {**matches[0], "removed_at": at, "removed_by": person}


def count_for(ctx: Ctx, voucher_type: str, voucher_id: str) -> int:
    """How many files the document still keeps."""
    return ctx.conn.execute(select(func.count()).select_from(m.attachment).where(
        m.attachment.c.company_id == ctx.company_id, m.attachment.c.voucher_type == voucher_type,
        m.attachment.c.voucher_id == voucher_id, m.attachment.c.removed_at.is_(None))).scalar()
