"""The company logo for the documents, set by a card from a held upload.

The person uploads a PNG or JPEG file on the page, then names its name on
this card; the engine stores its bytes in the file store and links them from
the company row. A later document draws those bytes. Removal takes the link
off; the stored bytes stay, so a document already sent keeps its own copy.
"""
from __future__ import annotations

import hashlib
from io import BytesIO
from typing import Annotated

from pydantic import Field, model_validator
from sqlalchemy import select

from . import files as file_store
from . import models as m
from . import uploads as held_uploads
from .common import Ctx, Refusal, audit
from .company_contracts import resolution_field
from .contracts import Input, Preview, Result, Shown, WriteContract, state_token
from .outcomes import committed_result

MAX_LOGO_BYTES = 1048576
MAX_LOGO_PIXELS = 2000

TYPE_SHORT = {
    "application/pdf": "PDF",
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "text/csv": "CSV",
}

PILLOW_FORMAT = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
}


_mark = resolution_field


def _committed(ctx: Ctx, key: str) -> Result | None:
    """A committed logo card by its operation key."""
    return committed_result(ctx, key, contract="set_company_logo")


def fmt_size(size: int) -> str:
    """A file size as the person reads it: exact bytes below 1 KB, else KB or MB."""
    if size < 1024:
        return f"{size} bytes"
    if size < 1024 * 1024:
        return f"{size / 1024:g} KB"
    return f"{size / (1024 * 1024):g} MB"


def short_type(media_type: str) -> str:
    """A stored media type as the person reads it: PDF, PNG, JPEG, CSV, else the type itself."""
    if media_type in TYPE_SHORT:
        return TYPE_SHORT[media_type]
    if "/" in media_type:
        return media_type.rsplit("/", 1)[-1].upper()
    return media_type


class SetCompanyLogo(Input):
    """Set the company logo from a held upload, or take it off.

    Either the uploaded file's name as the person said it, or remove true.
    Exactly one of the two.
    """

    file: Annotated[str | None, _mark("text")] = Field(
        default=None, min_length=1, max_length=200,
        description="The uploaded PNG or JPEG file's name as the person said it.")
    remove: bool | None = Field(
        default=None, description="True to take the logo off. Leave out to set one.")

    @model_validator(mode="after")
    def _one_of_two(self) -> "SetCompanyLogo":
        has_file = self.file is not None
        has_remove = self.remove is True
        if has_file == has_remove:
            raise ValueError("give either the file name or remove true, not both and not neither")
        if self.remove is not None and self.remove is not True:
            raise ValueError("remove is true to take the logo off")
        return self

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting the logo posts nothing, so it takes no date."""
        return True


def _current_logo(ctx: Ctx) -> tuple[str | None, str | None]:
    row = ctx.conn.execute(select(m.company.c.logo_sha256, m.company.c.logo_media_type).where(
        m.company.c.id == ctx.company_id)).mappings().one()
    return row["logo_sha256"], row["logo_media_type"]


def _pick_latest(rows: list[dict]) -> dict:
    return max(rows, key=lambda r: (r["created_at"], r["id"]))


def _read_pixels(data: bytes, media_type: str) -> tuple[int, int]:
    from PIL import Image

    try:
        with Image.open(BytesIO(data)) as img:
            width, height = img.size
            if width > MAX_LOGO_PIXELS or height > MAX_LOGO_PIXELS:
                raise Refusal(f"The logo is {width} by {height} pixels, over the "
                              f"{MAX_LOGO_PIXELS} by {MAX_LOGO_PIXELS} a logo holds; "
                              "nothing was changed.", "logo_too_large")
            img.load()
            seen = img.format
    except Refusal:
        raise
    except Exception:
        raise Refusal("The logo file cannot be read as an image; nothing was changed.",
                      "logo_unreadable") from None
    want = PILLOW_FORMAT.get(media_type)
    if want is None or seen != want:
        raise Refusal("The logo file cannot be read as an image; nothing was changed.",
                      "logo_unreadable") from None
    return width, height


def _set_plan(ctx: Ctx, inp: SetCompanyLogo) -> tuple[dict, bytes, int, int, str | None, str | None]:
    if inp.file is None or inp.remove is not None:
        raise Refusal("Give either the file name or remove true, not both.", "invalid_field",
                      field="file")
    picked = held_uploads.resolve(ctx, ctx.actor, [inp.file])
    upload = _pick_latest([u for u in picked if u["name"] == inp.file]) if picked else None
    if upload is None:
        held = held_uploads.held(ctx, ctx.actor)
        names = sorted({h["name"] for h in held})
        raise Refusal("No held upload has that name. Upload the file first; nothing was changed.",
                      "upload_unknown", options=names)
    row, data = held_uploads.read(ctx, upload["id"])
    media = row["media_type"]
    if media not in ("image/png", "image/jpeg"):
        raise Refusal(f"A logo is a PNG or JPEG file; {row['name']} is a {short_type(media)} file. "
                      "Nothing was changed.", "logo_type_refused")
    size = len(data)
    if size > MAX_LOGO_BYTES:
        raise Refusal(f"The logo file is {fmt_size(size)}, over the {fmt_size(MAX_LOGO_BYTES)} "
                      "a logo holds; nothing was changed.", "logo_too_large")
    width, height = _read_pixels(data, media)
    current_sha, current_type = _current_logo(ctx)
    return row, data, width, height, current_sha, current_type


def _remove_plan(ctx: Ctx, inp: SetCompanyLogo) -> tuple[str | None, str | None]:
    if inp.remove is not True or inp.file is not None:
        raise Refusal("Give either the file name or remove true, not both.", "invalid_field",
                      field="remove")
    current_sha, current_type = _current_logo(ctx)
    if current_sha is None or current_type is None:
        raise Refusal("No logo is set; nothing was changed.", "no_logo")
    return current_sha, current_type


def preview_company_logo(ctx: Ctx, inp: SetCompanyLogo) -> Preview:
    from .core_contracts import NOTHING_POSTED

    if inp.remove is True:
        current_sha, current_type = _remove_plan(ctx, inp)
        sh = Shown(ctx.currency)
        sh.line("Logo", short_type(current_type or ""))
        sh.line("Shows on", "documents from now on carry no logo; "
                             "a document already sent keeps its own copy")
        sh.book(NOTHING_POSTED)
        sh.title("Take the logo off")
        return Preview(sh.card(), state_token(ctx.company_id, current_sha or "none",
                                              current_type or "none"))
    row, data, width, height, current_sha, current_type = _set_plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("File", f"{row['name']} ({fmt_size(len(data))}, {short_type(row['media_type'])})")
    sh.line("Pixels", f"{width} by {height}")
    sh.line("Shows on", "each PDF document from now on: invoices, credit notes and quotes; "
                        "a document already sent keeps its own copy")
    sh.book(NOTHING_POSTED)
    sh.title("Set the company logo")
    return Preview(sh.card(), state_token(ctx.company_id, row["sha256"], row["media_type"],
                                          width, height, current_sha or "none",
                                          current_type or "none"))


def read_set_company_logo(ctx: Ctx, inp: SetCompanyLogo) -> list[tuple[str, str]]:
    if inp.remove is True:
        _remove_plan(ctx, inp)
        return [("company", ctx.company_id)]
    row, _data, _w, _h, _cur_sha, _cur_type = _set_plan(ctx, inp)
    return [("company", ctx.company_id), ("upload", row["id"])]


def commit_company_logo(ctx: Ctx, inp: SetCompanyLogo, key: str) -> Result:
    if inp.remove is True:
        _remove_plan(ctx, inp)
        c = m.company
        ctx.conn.execute(c.update().where(c.c.id == ctx.company_id).values(
            logo_sha256=None, logo_media_type=None))
        audit(ctx, "set_company_logo", "company", ctx.company_id, detail={"removed": True})
        return Result(f"Took the logo off {ctx.company_name}.", {"name": ctx.company_name})
    row, data, width, height, _cur_sha, _cur_type = _set_plan(ctx, inp)
    sha = hashlib.sha256(data).hexdigest()
    file_store.put(ctx, data, row["media_type"], ("company_logo", ctx.company_id))
    c = m.company
    ctx.conn.execute(c.update().where(c.c.id == ctx.company_id).values(
        logo_sha256=sha, logo_media_type=row["media_type"]))
    held_uploads.consume(ctx, row["id"])
    audit(ctx, "set_company_logo", "company", ctx.company_id,
          detail={"logo_sha256": sha, "logo_media_type": row["media_type"],
                  "width": width, "height": height, "size": len(data)})
    return Result(f"Saved the logo of {ctx.company_name}.", {"name": ctx.company_name})


SET_COMPANY_LOGO = WriteContract(
    "set_company_logo", "core", "write",
    "Set the company logo for the documents from an uploaded PNG or JPEG file, "
    "or take it off. Name the file as the person said it.",
    SetCompanyLogo, preview=preview_company_logo, commit=commit_company_logo,
    find_by_operation_key=_committed, read_set=read_set_company_logo,
    plain="set the company logo", planned_name="setting the company logo",
    moves_money=False,
    no_date_reason={"en": "setting the company logo posts nothing."}, policy_class="ask")

