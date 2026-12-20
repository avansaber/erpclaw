"""Attach, list and remove certificates on the inspection that carries them."""
from pydantic import Field

from sqlalchemy import select

from erpclaw_core import attachments, principals, uploads
from erpclaw_core.common import Ctx, Refusal, now
from erpclaw_core.contracts import Contract, Preview, Result, Shown, WriteContract
from erpclaw_core.models import upload

from . import APP, ATTACHMENT_TYPE, RECORDS_ONLY, committed, token
from .inspection import InspectionNumber, certificates_data, find_inspection

ATTACH = "attach_certificate"
REMOVE = "remove_certificate"
MAX_PER_CARD = 5


class AttachCertificate(InspectionNumber):
    files: list[str] | None = Field(default=None, max_length=5,
                                    description="Held file names. Leave empty to attach held certificates.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class RemoveCertificate(InspectionNumber):
    file: str = Field(min_length=1, max_length=200, description="The attached file's name.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _uploader(ctx: Ctx) -> str:
    preparer = ctx.extra.get("preparer_id")
    return principals.by_id(ctx.conn, preparer)["name"] if preparer else ctx.actor


def _picks(ctx: Ctx, person: str, names: list[str] | None) -> tuple[list[dict], bool]:
    try:
        rows = uploads.resolve(ctx, person, names or [])
        if not names:
            rows = [row for row in rows if attachments.carriable(row["media_type"])]
        if rows:
            for row in rows:
                attachments.check_carriable(row["name"], row["media_type"])
            return rows, not names and len(rows) > MAX_PER_CARD
    except Refusal as exc:
        if exc.code != "upload_unknown":
            raise
        unknown = exc
    else:
        unknown = Refusal("No file is held for you. Upload the file first.", "upload_unknown")
    query = select(upload.c.id).where(upload.c.company_id == ctx.company_id, upload.c.person == person,
                                      upload.c.expires_at <= now())
    if names:
        missing = set(names) - set(unknown.options)
        query = query.where(upload.c.name.in_(missing))
    if ctx.conn.execute(query.limit(1)).first() is not None:
        raise Refusal("The upload expired after 24 hours. Upload the file again; nothing was changed.", "upload_expired")
    raise unknown


def _files_changed() -> Refusal:
    return Refusal("The files changed since this card; ask again.", "quality_certificate_files_changed")


def _selection_digest(rows: list[dict]) -> str:
    return token(sorted((row["id"], row["sha256"], row["name"]) for row in rows))


def _checked_picks(ctx: Ctx, inp: AttachCertificate, expected: str):
    """The held files again, refusing when their IDs, hashes or names are no longer the ones the plan bound."""
    try:
        resolved, _ = _picks(ctx, _uploader(ctx), inp.files)
    except Refusal:
        raise _files_changed() from None
    if _selection_digest(resolved) != expected:
        raise _files_changed()


def _attach_plan(ctx: Ctx, inp: AttachCertificate):
    row = find_inspection(ctx, inp.inspection)
    files = attachments.files_for(ctx, ATTACHMENT_TYPE, row["id"])
    resolved, more = _picks(ctx, _uploader(ctx), inp.files)
    picked = resolved[:MAX_PER_CARD] if more else resolved
    if len(files) + len(picked) > attachments.MAX_PER_DOCUMENT:
        raise Refusal("A document holds at most 10 files. Remove one first; nothing was changed.", "too_many_files")
    hashes = [file["sha256"] for file in [*files, *picked]]
    if len(hashes) != len(set(hashes)):
        raise Refusal("That file is already attached to this inspection; nothing was changed.", "already_attached")
    return row, files, picked, more, _selection_digest(resolved)


def preview_attach(ctx: Ctx, inp: AttachCertificate) -> Preview:
    plan = _attach_plan(ctx, inp)
    row, files, picked, more, _ = plan
    ctx.extra["quality_certificate_plan"] = plan
    shown = Shown(ctx.currency)
    shown.title("Attach certificates to an inspection")
    shown.line("Inspection", row["number"])
    for file in picked:
        shown.line("File", file["name"])
    if more:
        shown.warning("More files are held. Attach the rest with another card.")
    shown.book(RECORDS_ONLY)
    return Preview(shown.card(), token(row["id"], files, picked, more))


def read_set_attach(ctx: Ctx, inp: AttachCertificate) -> list[tuple[str, str]]:
    row, files, picked, _, _ = ctx.extra.get("quality_certificate_plan") or _attach_plan(ctx, inp)
    return [("quality_inspection", row["id"]), *(("attachment", file["id"]) for file in files),
            *(("upload", file["id"]) for file in picked)]


def commit_attach(ctx: Ctx, inp: AttachCertificate, key: str) -> Result:
    plan = ctx.extra.get("quality_certificate_plan")
    if plan is None:
        raise _files_changed()
    row, _, picked, _, digest = plan
    _checked_picks(ctx, inp, digest)
    try:
        added = attachments.attach(ctx, person=ctx.actor, voucher_type=ATTACHMENT_TYPE, voucher_id=row["id"],
                                   upload_ids=[file["id"] for file in picked], operation_key=key)
    except Refusal as exc:
        if exc.code in ("upload_unknown", "upload_expired"):
            raise _files_changed() from None
        raise
    names = [file["name"] for file in added]
    return Result(f"Attached certificates to inspection {row['number']}.",
                  {"number": row["number"], "files": names})


def _remove_plan(ctx: Ctx, inp: RemoveCertificate):
    row = find_inspection(ctx, inp.inspection)
    files = attachments.files_for(ctx, ATTACHMENT_TYPE, row["id"])
    matches = [file for file in files if file["name"] == inp.file]
    if len(matches) != 1:
        raise Refusal("That inspection has no single certificate with that name.", "attachment_unknown",
                      field="file", options=sorted({file["name"] for file in files}))
    return row, files, matches[0]


def preview_remove(ctx: Ctx, inp: RemoveCertificate) -> Preview:
    row, files, picked = _remove_plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Remove a certificate from an inspection")
    shown.line("Inspection", row["number"])
    shown.line("File", picked["name"])
    shown.book(RECORDS_ONLY)
    return Preview(shown.card(), token(row["id"], files, picked["id"]))


def read_set_remove(ctx: Ctx, inp: RemoveCertificate) -> list[tuple[str, str]]:
    row, files, _ = _remove_plan(ctx, inp)
    return [("quality_inspection", row["id"]), *(("attachment", file["id"]) for file in files)]


def commit_remove(ctx: Ctx, inp: RemoveCertificate, key: str) -> Result:
    row = find_inspection(ctx, inp.inspection)
    gone = attachments.remove(ctx, person=ctx.actor, voucher_type=ATTACHMENT_TYPE,
                              voucher_id=row["id"], name=inp.file, operation_key=key)
    return Result(f"Removed {gone['name']} from inspection {row['number']}.",
                  {"number": row["number"], "file": gone["name"]})


def list_certificates(ctx: Ctx, inp: InspectionNumber) -> Result:
    row = find_inspection(ctx, inp.inspection)
    files = certificates_data(ctx, row["id"])
    text = "\n".join(f"{file['name']} · {file['added_by']} · {file['created_at']}" for file in files)
    return Result(text or f"Inspection {row['number']} has no certificates.",
                  {"number": row["number"], "certificates": files})


CONTRACTS = [
    WriteContract(ATTACH, APP, "write", "Attach held certificate files to an inspection by file name.",
                  AttachCertificate, preview=preview_attach, commit=commit_attach, read_set=read_set_attach,
                  find_by_operation_key=lambda ctx, key: committed(ctx, key, ATTACH),
                  amounts=(), moves_money=False, policy_class="routine",
                  no_date_reason={"en": "Attaching certificates posts nothing to the books."}),
    Contract("list_certificates", APP, "read", "List the certificates attached to an inspection.",
             InspectionNumber, run=list_certificates),
    WriteContract(REMOVE, APP, "write", "Remove a certificate from an inspection by file name.",
                  RemoveCertificate, preview=preview_remove, commit=commit_remove, read_set=read_set_remove,
                  find_by_operation_key=lambda ctx, key: committed(ctx, key, REMOVE),
                  amounts=(), moves_money=False, policy_class="deletion",
                  no_date_reason={"en": "Removing certificates posts nothing to the books."}),
]
