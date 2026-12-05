"""Held uploads: bytes from outside, outside the books, for 24 hours.

A signed-in person drops a file on the page (`POST /upload`); the bytes are held in a holding folder under the
files root, with one `upload` row, until an approved card attaches them to a document (`attachments.attach`), or
24 hours pass and they are pruned. Holding is not a write to the books: the bytes never
touch `file_object` until a card attaches them.

The model never sends an upload id: the sales actions list a person's
held uploads with `held` and pick them by the names the owner said (`resolve`).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import unicodedata
from pathlib import Path

from sqlalchemy import select

from . import files, models as m
from .common import Ctx, Refusal, new_id, now
from .files import COMPANY_NAME
from .plugins import enabled_upload_types

log = logging.getLogger(__name__)

HOLD = dt.timedelta(hours=24)
HOLDING_FOLDER = "uploads"


def holding_path(root: Path, company_id: str, upload_id: str) -> Path:
    """An upload's bytes under `root`, only for an engine-made company id and upload id: a name from a row never
    leaves the root."""
    if not isinstance(company_id, str) or not COMPANY_NAME.match(company_id):
        raise files.FileCheckFailed(f"a held upload's company id is not one the engine makes: {company_id!r:.60}")
    if not isinstance(upload_id, str) or not COMPANY_NAME.match(upload_id):
        raise files.FileCheckFailed(f"a held upload's id is not one the engine makes: {upload_id!r:.60}")
    path = root / company_id / HOLDING_FOLDER / upload_id
    if not path.resolve(strict=False).is_relative_to(root.resolve(strict=False)):
        raise files.FileCheckFailed("a held upload's path leaves its root")
    return path


def check_name(name) -> None:
    """The outbox rule for an attachment's name: 1 to 200 characters, no control character, no path separator."""
    if (not isinstance(name, str) or not 1 <= len(name) <= 200 or "/" in name or "\\" in name
            or any(unicodedata.category(c) == "Cc" for c in name)):
        log.warning("attachment_name: a held name breaks the name rule")
        raise Refusal("An attachment's name is 1 to 200 characters, with no line break, control character, slash or "
                      "backslash.", "attachment_name")


def _forget(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass  # already gone, or unreadable here: the row is what decides, and it goes next


def prune_expired(ctx: Ctx) -> int:
    """Delete this company's uploads past their 24 hours, rows and bytes; returns how many went."""
    at = now()
    gone = 0
    expired = ctx.conn.execute(select(m.upload.c.id).where(
        m.upload.c.company_id == ctx.company_id, m.upload.c.expires_at <= at)).scalars().all()
    if not expired:
        return 0
    root = files.root_dir(ctx.conn)
    for uid in expired:
        try:
            _forget(holding_path(root, ctx.company_id, uid))
        except files.FileCheckFailed:
            pass
        ctx.conn.execute(m.upload.delete().where(m.upload.c.id == uid,
                                                 m.upload.c.company_id == ctx.company_id))
        gone += 1
    if gone:
        log.warning("upload_pruned: %d held upload(s) expired after 24 hours", gone)
    return gone


def hold(ctx: Ctx, person: str, name: str, data: bytes | bytearray) -> dict:
    """Hold bytes from outside for 24 hours: checked (`files.prepare_file`), written under the holding folder, one
    row. Returns the row's id, name, type, size and expiry. Expired uploads of the company are pruned first. CSV
    text is held only while a plugin enabled in these books declares it reads held CSV; the name lets a `.csv` file
    of one column be held as CSV."""
    check_name(name)
    media_type, clean = files.prepare_file(data, csv=files.CSV_TYPE in enabled_upload_types(ctx.conn), name=name)
    prune_expired(ctx)
    sha, at = hashlib.sha256(clean).hexdigest(), now()
    uid = new_id()
    try:
        root = files._ensure_root(ctx.conn)
        path = holding_path(root, ctx.company_id, uid)
        files._make_dirs(path.parent)
        files._write_durably(path, clean)
    except OSError as exc:
        log.warning("file_not_saved: path=<key>; %s", type(exc).__name__)
        raise Refusal("The file could not be saved safely.", "file_not_saved") from None
    expires = at + HOLD
    ctx.conn.execute(m.upload.insert().values(
        id=uid, company_id=ctx.company_id, person=person, name=name, media_type=media_type, size=len(clean),
        sha256=sha, created_at=at, expires_at=expires))
    return {"id": uid, "name": name, "media_type": media_type, "size": len(clean), "sha256": sha,
            "created_at": at, "expires_at": expires}


def held(ctx: Ctx, person: str) -> list[dict]:
    """The person's uploads still held (not expired), oldest first: id, name, type, size, held since and expiry."""
    rows = ctx.conn.execute(select(m.upload).where(
        m.upload.c.company_id == ctx.company_id, m.upload.c.person == person,
        m.upload.c.expires_at > now()).order_by(m.upload.c.created_at, m.upload.c.id)).mappings().all()
    return [{"id": r["id"], "name": r["name"], "media_type": r["media_type"], "size": r["size"],
             "sha256": r["sha256"], "created_at": r["created_at"], "expires_at": r["expires_at"]} for r in rows]


def resolve(ctx: Ctx, person: str, names: list[str]) -> list[dict]:
    """The person's held uploads with exactly these names, in the names' order; an unknown name refuses with the
    held names as choices. No names: every held upload."""
    kept = held(ctx, person)
    if not names:
        return kept
    by_name = {}
    for row in kept:
        by_name.setdefault(row["name"], []).append(row)
    missing = [n for n in names if n not in by_name]
    if missing:
        log.warning("upload_unknown: %d name(s) match no held upload", len(missing))
        raise Refusal("No held upload has that name. Upload the file first; nothing was changed.", "upload_unknown",
                      options=sorted(by_name))
    picked, seen = [], set()
    for n in dict.fromkeys(names):  # a repeated name attaches its files once
        for row in by_name[n]:
            if row["id"] not in seen:
                seen.add(row["id"])
                picked.append(row)
    return picked


def read(ctx: Ctx, upload_id: str) -> tuple[dict, bytes]:
    """A held upload's row and bytes, only while held, whole and of this company; an expired upload is pruned and
    refused, as is one that is missing, another company's, or damaged on disk."""
    row = ctx.conn.execute(select(m.upload).where(
        m.upload.c.id == upload_id, m.upload.c.company_id == ctx.company_id)).mappings().first()
    if row is None:
        log.warning("upload_unknown: upload_id=<key>")
        raise Refusal("No held upload has that name. Upload the file first; nothing was changed.", "upload_unknown")
    row = dict(row)
    if row["expires_at"] <= now():
        consume(ctx, upload_id)
        log.warning("upload_expired: a held upload expired after 24 hours")
        raise Refusal("The upload expired after 24 hours. Upload the file again; nothing was changed.",
                      "upload_expired")
    try:
        data = holding_path(files.root_dir(ctx.conn), row["company_id"], row["id"]).read_bytes()
    except OSError:
        data = None
    if data is None or len(data) != row["size"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
        consume(ctx, upload_id)
        log.warning("upload_expired: a held upload's bytes are gone or damaged")
        raise Refusal("The upload expired after 24 hours. Upload the file again; nothing was changed.",
                      "upload_expired")
    return row, data


def consume(ctx: Ctx, upload_id: str) -> None:
    """Forget a held upload, row and bytes: after a card attached it, or after it expired."""
    row = ctx.conn.execute(select(m.upload.c.id).where(
        m.upload.c.id == upload_id, m.upload.c.company_id == ctx.company_id)).first()
    if row is None:
        return
    try:
        _forget(holding_path(files.root_dir(ctx.conn), ctx.company_id, upload_id))
    except (OSError, files.FileCheckFailed):
        pass
    ctx.conn.execute(m.upload.delete().where(m.upload.c.id == upload_id,
                                             m.upload.c.company_id == ctx.company_id))
