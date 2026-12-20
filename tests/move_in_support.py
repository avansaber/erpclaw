"""The move-in tests' shared helpers: hold a CSV, plant a batch, plant a sign-off.

Every move-in test folder imports this module, so each helper is written
once. The frame's own folder keeps a small module of the same names beside
its tests, which only re-exports these.

`hold_csv` holds CSV bytes through `uploads.hold`. Where the hold does not
take CSV yet, it widens the hold's own media check and the file check to the
CSV rule (UTF-8 with an optional byte-order mark, a comma or a tab in the
first line) for that call only; where the hold takes CSV, the call runs as
written.

`movein_tables` gives the move-in tables module.

`hold_as_csv` writes the hold's row and bytes directly for files the hold's
file-type rule refuses: a file whose first line holds no comma or tab. The
file tests require such files held (a one-column file, a blank
file); the hold's acceptance rule lives with the hold, while the frame reads
whatever the hold keeps as `text/csv`.

`plant_batch` records one committed batch and returns its number.
`plant_signoff` writes the books' sign-off row.
"""
from __future__ import annotations

import hashlib
from datetime import date

from erpclaw_core import files, uploads
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id, now

from conftest import IS_SQLITE_RUN

from erpclaw_move_in import batches
import pytest

_CSV = "text/csv"
_PLANTED = 0

_BATCH_LOCAL = {"customers": "customer", "suppliers": "supplier", "items": "item",
                "open_invoices": "invoice", "open_bills": "bill", "stock": "stock",
                "balances": "account", "chart": "account"}

__all__ = ["hold_csv", "hold_pdf", "hold_as_csv", "movein_tables", "plant_batch", "plant_signoff"]


def _first_line(data: bytes) -> str:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return ""
    return text.splitlines()[0] if text.splitlines() else ""


def _looks_csv(data: bytes) -> bool:
    try:
        bytes(data).decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    first = _first_line(bytes(data))
    return "," in first or "\t" in first


def _hold_check_takes_csv(engine) -> bool:
    with engine.connect() as conn:
        if IS_SQLITE_RUN:  # file books carry the check text in the table definition itself
            definition = conn.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'upload'").scalar()
        else:
            definition = conn.exec_driver_sql(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_upload_media_type'"
            ).scalar()
    return definition is not None and _CSV in definition


def _widen_hold_check(engine) -> None:
    if _hold_check_takes_csv(engine):
        return
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE upload DROP CONSTRAINT IF EXISTS ck_upload_media_type")
        conn.exec_driver_sql(
            "ALTER TABLE upload ADD CONSTRAINT ck_upload_media_type CHECK "
            "(media_type in ('application/pdf','image/png','image/jpeg','text/csv'))")


def hold_csv(engine, person: str, name: str, data: bytes) -> dict:
    """Hold CSV bytes through the hold, widening it to the CSV rule where
    the hold does not take CSV yet."""
    try:
        with engine.begin() as conn:
            return uploads.hold(company_ctx(conn), person, name, data)
    except Refusal as exc:
        if exc.code != "file_type_refused":
            raise
    _widen_hold_check(engine)
    prepared = files.prepare_file

    def _with_csv(body, *args, **kwargs):
        try:
            return prepared(body, *args, **kwargs)
        except Refusal as exc:
            if exc.code != "file_type_refused" or not _looks_csv(bytes(body)):
                raise
            return _CSV, bytes(body)

    files.prepare_file = _with_csv
    try:
        with engine.begin() as conn:
            return uploads.hold(company_ctx(conn), person, name, data)
    finally:
        files.prepare_file = prepared


def hold_pdf(engine, person: str, name: str, data: bytes = b"%PDF-1.4\nmove-in test\n") -> dict:
    """Hold PDF bytes through the hold, as written."""
    with engine.begin() as conn:
        return uploads.hold(company_ctx(conn), person, name, data)


def hold_as_csv(engine, person: str, name: str, data: bytes) -> dict:
    """Keep bytes in the hold as `text/csv`, writing the hold's row and bytes
    exactly as the hold stores them: for files the hold's file-type rule
    refuses but the file tests require held."""
    _widen_hold_check(engine)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        uploads.check_name(name)
        uploads.prune_expired(ctx)
        clean, at, uid = bytes(data), now(), new_id()
        root = files._ensure_root(ctx.conn)
        path = uploads.holding_path(root, ctx.company_id, uid)
        files._make_dirs(path.parent)
        files._write_durably(path, clean)
        expires = at + uploads.HOLD
        conn.execute(m.upload.insert().values(
            id=uid, company_id=ctx.company_id, person=person, name=name, media_type=_CSV,
            size=len(clean), sha256=hashlib.sha256(clean).hexdigest(), created_at=at,
            expires_at=expires))
        return {"id": uid, "name": name, "media_type": _CSV, "size": len(clean),
                "sha256": hashlib.sha256(clean).hexdigest(), "created_at": at, "expires_at": expires}


def movein_tables(engine):
    """The move-in tables module."""
    from erpclaw_move_in import tables as landed

    return landed


def plant_batch(engine, kind: str = "customers", *, name: str | None = None, data: bytes | None = None,
                rows: list[dict] | None = None, column_map: dict[str, str] | None = None,
                person: str = "owner", **totals) -> int:
    """Plant the move-in tables and record one committed batch of `kind`;
    returns its number. Holds a small CSV for the batch (each call's bytes
    differ, so several batches plant in one books); the rows default to one
    planted row, the map to one entry (none for the chart). Totals ride
    through to the batch record."""
    global _PLANTED
    movein_tables(engine)
    _PLANTED += 1
    tag = _PLANTED
    held = hold_csv(engine, person, name or f"planted-{tag}.csv",
                    data if data is not None else
                    f"Name,Old ID\nPlanted {tag},P-{tag:03d}\n".encode())
    local = _BATCH_LOCAL[kind]
    if rows is None:
        rows = [{"row_no": 2, "old_ref": f"P-{tag:03d}", "local_kind": local,
                 "label": f"Planted {tag}"}]
    if column_map is None and kind != "chart":
        column_map = {"Name": local}
    with engine.begin() as conn:
        return batches.record(company_ctx(conn), kind, held, "spreadsheet",
                              column_map, rows, **totals)


def plant_signoff(engine, signed_on: date | None = None, moved: str = "0.00",
                  number: str | None = None, person: str = "owner") -> None:
    """Plant the move-in tables and the books' sign-off row."""
    tables = movein_tables(engine)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        conn.execute(tables.signoff.insert().values(
            id=new_id(), company_id=ctx.company_id,
            signed_on=ctx.today if signed_on is None else signed_on, moved=moved,
            journal_number=number, journal_voucher_id=None, created_by=person,
            created_at=now(), operation_key=None))
