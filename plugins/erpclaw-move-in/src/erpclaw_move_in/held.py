"""A held move-in file, read by its name.

The person drops the file in the chat; it waits in the hold, and code reads
it by the name the person gave it. The file never passes through the model:
the model names only the file and the column map. A held upload stays held:
this read never consumes it, so importing the same bytes again refuses as an
imported file, not as an unknown upload.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core import principals, uploads
from erpclaw_core.common import Ctx, Refusal, now

FORMAT_TEXT = "ERPClaw imports CSV files. Save the spreadsheet as CSV and drop it again."
EXPIRED_TEXT = "The upload expired after 24 hours. Upload the file again; nothing was changed."


@dataclass(frozen=True)
class HeldFile:
    """A held upload read for an import: its name, upload id, sha256, bytes
    and content type."""

    name: str
    upload_id: str
    sha256: str
    data: bytes
    content_type: str


def _person(ctx: Ctx) -> str:
    """The person whose held uploads this call reads: the card's preparer on
    the card path (also at approval, when another person approves), else the
    signed-in person, as the file tools pass it."""
    preparer_id = ctx.extra.get("preparer_id")
    if preparer_id is None:
        return ctx.actor
    return principals.by_id(ctx.conn, preparer_id)["name"]


def _expired(ctx: Ctx, person: str, name: str) -> bool:
    """Whether the person holds an expired upload of this name."""
    return ctx.conn.execute(select(m.upload.c.id).where(
        m.upload.c.company_id == ctx.company_id, m.upload.c.person == person,
        m.upload.c.name == name, m.upload.c.expires_at <= now()).limit(1)).first() is not None


def held_file(ctx: Ctx, name: str) -> HeldFile:
    """The card person's held upload of exactly this name, with its bytes.

    Two held uploads of one name read the newest: the person may drop a
    corrected file. An unknown name refuses with the hold's own refusal and
    its held names as choices; a name held only past its 24 hours refuses as
    expired. A held file that is not a CSV refuses: the move-in reads CSV
    files only.
    """
    person = _person(ctx)
    try:
        matches = uploads.resolve(ctx, person, [name])
    except Refusal as exc:
        if exc.code == "upload_unknown" and _expired(ctx, person, name):
            raise Refusal(EXPIRED_TEXT, "upload_expired") from None
        raise
    newest = max(matches, key=lambda row: (row["created_at"], row["id"]))
    row, data = uploads.read(ctx, newest["id"])
    if row["media_type"] != "text/csv":
        raise Refusal(FORMAT_TEXT, "import_format_unknown", field="file")
    return HeldFile(name=row["name"], upload_id=row["id"], sha256=row["sha256"],
                    data=data, content_type=row["media_type"])
