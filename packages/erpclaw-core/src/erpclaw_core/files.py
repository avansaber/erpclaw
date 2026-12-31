"""The file store: a document's files, immutable and content-addressed, under the books' own file root.

A file reaches the disk before any row names it: the bytes are written to a temporary name, synced, renamed to their
content name and the folder synced, and only then is the row inserted, in the caller's transaction. Every folder made
on the way is synced, and its parent after it. So a committed row always names a file that reached the disk, and an
interruption leaves at most a file no row names.

The root of the books' files is named after the books' database name, and holds a marker with the books' identity
and that name, so the engine never reads another books' files under a name that matches by accident."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
from pathlib import Path

from sqlalchemy import func, inspect, select, text
from sqlalchemy.engine import Connection, Engine

from . import dialect, models as m
from .common import Ctx, Refusal, new_id, now
from .db import books_id, data_root, read_only
from .plugins import BooksRefused
from .plugin_text import say

log = logging.getLogger(__name__)

MEDIA_TYPES = ("application/pdf", "image/png", "image/jpeg")
PDF_TYPE, PNG_TYPE, JPEG_TYPE = MEDIA_TYPES
# A held upload only, never a stored file: bytes a plugin reads from the hold stay there, outside the books.
CSV_TYPE = "text/csv"
# The feedback file (feedback.py): JSON text, stored only for the feedback voucher, and that voucher stores nothing
# else. It is not in MEDIA_TYPES, which the attachments and the uploads read, so no document ever carries it.
FEEDBACK_TYPE = "application/json"
FEEDBACK_VOUCHER = "feedback"
MAX_SIZE = 10 * 1024 * 1024
ROOT_MARKER = "ROOT.json"
ROOT_FORMAT = 1
LOCK_CLASS = 7_303_615  # the advisory lock class of a stored file's bytes; the key is taken from its sha256
SHA_NAME = re.compile(r"^[0-9a-f]{64}$")
COMPANY_NAME = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")  # a company id: a UUID


class FilesRefused(BooksRefused):
    """The books' files are missing or belong to other books: the engine does not open them."""


def fault(point: str) -> None:
    """Called after each durable step of a put; a test replaces it to crash there."""


# --- where the files are -----------------------------------------------------------------------------------------

def files_dir() -> Path:
    return data_root() / "files"


def root_name(database: str) -> str:
    """The root folder of a database's files: `db-` and the lowercase hex of the name's exact UTF-8 bytes, so two
    distinct names never share a folder, even where file names ignore case."""
    return "db-" + database.encode("utf-8").hex()


def database_name(conn: Connection) -> str:
    """The books' name: the catalog name on PostgreSQL, the file stem on SQLite."""
    return dialect.database_name(conn)


def root_dir(conn: Connection) -> Path:
    return files_dir() / root_name(database_name(conn))


def file_path(root: Path, company_id: str, sha256: str) -> Path:
    """A stored file's path under `root`, only for a company id of UUID shape and a sha256 of 64 lowercase hex: a
    name from an untrusted backup never leaves the root."""
    if not isinstance(company_id, str) or not COMPANY_NAME.match(company_id):
        raise FileCheckFailed(f"a stored file's company id is not one the engine makes: {company_id!r:.60}")
    if not isinstance(sha256, str) or not SHA_NAME.match(sha256):
        raise FileCheckFailed(f"a stored file's sha256 is not 64 lowercase hex characters: {sha256!r:.80}")
    path = root / company_id / sha256[:2] / sha256
    if not path.resolve(strict=False).is_relative_to(root.resolve(strict=False)):
        raise FileCheckFailed("a stored file's path leaves its root")
    return path


# --- durable writes ------------------------------------------------------------------------------------------------

def _sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _make_dirs(path: Path) -> None:
    """Make each missing folder on the path, from the top: each new folder synced, then its parent."""
    missing = []
    p = path
    while not p.exists():
        missing.append(p)
        p = p.parent
    for folder in reversed(missing):
        try:
            folder.mkdir()
        except FileExistsError:  # made at the same moment by another put; synced below all the same
            pass
        fault("after_mkdir")
        _sync_dir(folder)
        _sync_dir(folder.parent)
        fault("after_dir_sync")


def _home_problem() -> str | None:
    """The engine never makes a folder above its home: the home may be made, its parent must already exist. So the
    highest entry an interrupted put can leave unsynced is the home's own, in the home's parent. Returns what is
    wrong, in words for the operator (it names paths), or None."""
    home = Path(os.path.abspath(data_root()))
    if home.parent.is_dir():
        return None
    return (f"The engine's home {home} cannot be made: its folder {home.parent} does not exist. Create it, or set "
            "ERPCLAW_HOME to a folder that does.")


def _home_ready() -> None:
    """For a put, which runs inside an approved card's commit and so can reach the owner in chat: the owner reads
    business words, and the log records the failure with names redacted."""
    problem = _home_problem()
    if problem:
        log.warning("files_home_missing: engine home <key> cannot be made; parent <key> does not exist")
        raise Refusal(say("files_home_missing"), "files_home_missing")


def _sync_path(path: Path) -> None:
    """Sync a file or folder, then each folder above it up to the engine home, then the home's parent: so what an
    interrupted put or restore left behind (made, renamed, never synced, the home itself included) has reached the
    disk before a row names it or a database is published. The one routine both use, with one bound. Only the home's
    parent may refuse to be opened (it is not the engine's)."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    home = os.path.abspath(data_root())
    folder = Path(os.path.abspath(path.parent))
    while str(folder) != home and folder != folder.parent:
        _sync_dir(folder)
        folder = folder.parent
    _sync_dir(folder)  # the home
    try:
        _sync_dir(folder.parent)  # the home's own entry
    except PermissionError:
        pass
    fault("after_path_sync")


def _write_durably(path: Path, data: bytes) -> None:
    """Write the bytes under a temporary name, sync, rename to `path`, sync the folder."""
    tmp = path.with_name(f".tmp-{new_id()}")
    with open(tmp, "xb") as f:
        f.write(data)
        f.flush()
        fault("after_write")
        os.fsync(f.fileno())
    fault("after_file_sync")
    os.replace(tmp, path)
    fault("after_rename")
    _sync_dir(path.parent)
    fault("after_folder_sync")


def _canonical(value: dict) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


# --- the root marker -----------------------------------------------------------------------------------------------

def _marker(books: str, database: str) -> bytes:
    return (_canonical({"books_id": books, "database": database, "format": ROOT_FORMAT}) + "\n").encode("utf-8")


def read_marker(root: Path) -> dict | None:
    """The root's marker, when it is exactly the shape the engine writes; None when there is none; a refusal when
    it is not that shape."""
    path = root / ROOT_MARKER
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        doc = None
    if (not isinstance(doc, dict) or set(doc) != {"books_id", "database", "format"} or doc["format"] != ROOT_FORMAT
            or not isinstance(doc["books_id"], str) or not isinstance(doc["database"], str)):
        raise FilesRefused(f"The marker {path} is not one this engine wrote; restore the books' files, or point "
                           "the engine at the books they belong to.")
    return doc


def _other_names(books: str, database: str) -> list[str]:
    """The names of other databases whose roots, under the files folder, hold the files of these books: a folder
    that a person copied from a backup keeps the name of the database it was made for."""
    base = files_dir()
    names = []
    for folder in sorted(base.glob("db-*")) if base.is_dir() else []:
        try:
            doc = read_marker(folder)
        except FilesRefused:
            continue
        if doc and doc["books_id"] == books and doc["database"] != database:
            names.append(folder.name)
    return names


def _is_live_folder_of(root: Path, database: str) -> bool:
    """Whether `root` is, or is a link to, the folder that the database named in its marker uses: its files are not
    a copy that this database may take over, they belong to that database as they stand."""
    if root.is_symlink():
        return True
    return root.resolve() == (files_dir() / root_name(database)).resolve()


def _marker_problem(root: Path, books: str, database: str, *, redact: bool = False) -> str | None:
    """What is wrong with the root for the operator; names can be redacted for diagnostics. A root that holds the
    files of these books under an older database name (the folder of a restore under another name, copied to the
    name of the new database) is taken over: its marker gets the new name, and nothing is wrong."""
    folder = "<key>" if redact else f"files/{root.name}"
    if not root.is_dir():
        found = _other_names(books, database)
        if found and not redact:
            return (f"The files of these books are not in {folder}, the folder for the database named {database}. "
                    f"They are in files/{found[0]}. Copy that folder to {folder} (keep the copy of your backup "
                    "where it is), then start the books again.")
        return (f"The files of these books are not in {folder}"
                + ("" if redact else f", the folder for the database named {database}")
                + "; copy the db- folder from the files folder of your backup there, or point the engine at the books they "
                "belong to.")
    doc = read_marker(root)
    if doc is None:
        return (f"The files of these books are not in {folder} (its marker is missing); restore them, or point the "
                "engine at the books they belong to.")
    if doc["books_id"] != books:
        return (f"The files in {folder} belong to other books. Put the files folder of the backup of these books "
                "there instead.")
    if doc["database"] != database and _is_live_folder_of(root, doc["database"]):
        return (f"The folder {folder} is also the files folder of the database named "
                f"{'<key>' if redact else doc['database']}, so the two would share it. Each database needs its own "
                "copy of the folder: make a copy, not a link, and put it at the name of this database.")
    if doc["database"] != database:
        try:
            _write_durably(root / ROOT_MARKER, _marker(books, database))
        except OSError as exc:
            log.warning("files_marker_not_written: %s", type(exc).__name__)
            return (f"The files in {folder} are these books' files, but their marker could not be changed to the "
                    "name of this database; make the folder writable, then start the books again.")
        log.info("files_root_taken_over: the marker of a root now names this database")
    return None


def _ensure_root(conn: Connection) -> Path:
    """The books' root, made with its marker before its first file; refused when it belongs to other books."""
    database, books = database_name(conn), books_id(conn)
    root = files_dir() / root_name(database)
    if not (root / ROOT_MARKER).exists():
        _home_ready()
        _make_dirs(root)
        _write_durably(root / ROOT_MARKER, _marker(books, database))
    _sync_path(root / ROOT_MARKER)  # a marker an interrupted first put left is made durable too
    problem = _marker_problem(root, books, database, redact=True)
    if problem:
        log.warning("files_not_these_books: %s", problem)
        raise Refusal(say("files_not_these_books"), "files_not_these_books")
    return root


def _case_twins(database: str) -> list[str]:
    """Hand-made roots naming a database that differs from this one only in case, on a file system that ignores
    case: a root whose folder is not the one its marker's name encodes. Two real books named apart only by case
    have their own folders, each the one its name encodes, and both start."""
    base = files_dir()
    if not base.is_dir() or not Path(str(base).swapcase()).exists():  # a case-sensitive file system
        return []
    twins = []
    for root in base.glob("db-*"):
        try:
            doc = read_marker(root)
        except FilesRefused:
            continue
        if (doc and doc["database"] != database and doc["database"].lower() == database.lower()
                and root.name != root_name(doc["database"])):
            twins.append(doc["database"])
    return sorted(twins)


def check_root(engine: Engine) -> None:
    """At startup: books that have stored files open only when their root is theirs: present, marked, with their identity and name. Books
    with no file yet open, and their root is made with their first file. Never deletes anything."""
    with read_only(engine) as conn:
        if not inspect(conn).has_table("file_object"):
            return
        if conn.execute(select(m.file_object.c.id).limit(1)).first() is None:
            return
        database, books = database_name(conn), books_id(conn)
    root = files_dir() / root_name(database)
    problem = _marker_problem(root, books, database)
    if problem:
        raise FilesRefused(problem)
    twins = _case_twins(database)
    if twins:
        raise FilesRefused(f"The files folder holds a root for {', '.join(twins)} beside {database}, names that "
                           "differ only in case on this file system; remove or rename the root that is not theirs.")


# --- what the bytes are --------------------------------------------------------------------------------------------
#
# The first bytes decide the type: a name that says ".pdf" on other bytes never makes
# it one. The sniff reads a small prefix only; the PDF scan reads the whole file, which is what it needs. Nothing
# logged here names the bytes.

PNG_MAGIC = bytes((0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A))
PDF_MAGIC = b"%PDF-"
PDF_LEADING = b" \t\r\n\f\x00"  # blank bytes some writers emit before the header
JPEG_SOI = bytes((0xFF, 0xD8))
# A PDF name token of JavaScript or other active content: a viewer runs it, so the file is refused. Case
# counts (PDF names are case-sensitive); the next byte must end the name, so "/JSON" or prose never matches. Plain
# /OpenAction (a jump to a page) is not listed: with JavaScript it holds /JavaScript too, and is caught that way.
# Only plain tokens are found: JavaScript hidden inside a compressed stream is out of this check's reach.
PDF_ACTIVE = re.compile(rb"/(JavaScript|JS|AA|Launch|XFA|EmbeddedFiles|RichMedia)(?=[\s/<>\[\]()%{\x00]|$)")
TYPE_REFUSED_TEXT = "Only PDF, PNG or JPEG files can be saved. Please choose one of those; nothing was changed."
CSV_REFUSED_TEXT = ("Only PDF, PNG, JPEG or CSV files can be saved. Please choose one of those; "
                    "nothing was changed.")


def _first_line(text: str) -> str:
    """The text up to its first line break, or the whole text."""
    return text.split("\n", 1)[0].split("\r", 1)[0]


def csv_text(data: bytes) -> tuple[str, str]:
    """The decoded text of CSV bytes, without a leading byte-order mark, and its delimiter: a tab when the first
    line (up to the first line break, or the whole file) holds a tab and no comma, else a comma. Raises
    `UnicodeDecodeError` when the bytes are not UTF-8."""
    text = bytes(data).decode("utf-8").removeprefix("\ufeff")
    first = _first_line(text)
    return text, "\t" if "\t" in first and "," not in first else ","


def is_csv(data: bytes | bytearray) -> bool:
    """Whether the bytes read as CSV text: UTF-8 (one leading byte-order mark allowed) whose first line, up to
    the first line break or the whole file, holds a comma or a tab."""
    try:
        text, _ = csv_text(data)
    except UnicodeDecodeError:
        return False
    first = _first_line(text)
    return "," in first or "\t" in first


def is_csv_name(name: str | None) -> bool:
    """Whether a file's name ends in `.csv`, in any case ("customers.CSV" too)."""
    return isinstance(name, str) and name[-4:].lower() == ".csv"


def csv_name_text(data: bytes | bytearray) -> str | None:
    """The text of bytes held as a CSV for their `.csv` name, without a leading byte-order mark: UTF-8 with no NUL
    character (bytes with NUL characters are UTF-16 or binary, not text). None when the bytes are not such text."""
    try:
        text, _ = csv_text(data)
    except UnicodeDecodeError:
        return None
    return None if "\x00" in text else text


def sniff_media_type(data: bytes | bytearray) -> str:
    """The type the first bytes name: PDF, PNG or JPEG. Anything else is refused, whatever the file's name says."""
    head = bytes(data[:64])
    if head[:8] == PNG_MAGIC:
        return PNG_TYPE
    if len(head) >= 3 and head[0] == 0xFF and head[1] == 0xD8 and head[2] == 0xFF:
        return JPEG_TYPE
    if head.lstrip(PDF_LEADING)[:5] == PDF_MAGIC:
        return PDF_TYPE
    log.warning("file_type_refused: the first bytes name no supported type")
    raise Refusal(TYPE_REFUSED_TEXT, "file_type_refused")


def check_pdf(data: bytes | bytearray) -> None:
    """Refuse a PDF with JavaScript or other active content; a plain document passes."""
    if PDF_ACTIVE.search(bytes(data)):
        log.warning("pdf_active_content: a name of active content was found")
        raise Refusal("The PDF holds JavaScript or other active content, so it was refused; nothing was changed.",
                      "pdf_active_content")


def _jpeg_refused() -> Refusal:
    log.warning("file_type_refused: the JPEG markers cannot be read")
    return Refusal(TYPE_REFUSED_TEXT, "file_type_refused")


def strip_jpeg_metadata(data: bytes | bytearray) -> bytes:
    """The JPEG without its APP1 segments (Exif and XMP: where a photo was taken hides there); every other byte is
    kept, so the picture itself is untouched. A JPEG whose markers cannot be read is refused."""
    raw = bytes(data)
    if len(raw) < 4 or raw[0] != 0xFF or raw[1] != 0xD8 or raw[2] != 0xFF:
        raise _jpeg_refused()
    out, pos, end = bytearray(raw[:2]), 2, len(raw)
    while pos < end:
        if raw[pos] != 0xFF:
            raise _jpeg_refused()
        while pos < end and raw[pos] == 0xFF:  # fill bytes before the marker
            pos += 1
        if pos >= end:
            raise _jpeg_refused()
        marker = raw[pos]
        pos += 1
        if marker == 0x00 or marker == 0xD9:  # stuffed zero outside scan data, or an end with no image data (SOS
            raise _jpeg_refused()  # returns directly, so the loop only meets EOI before any image data)
        if marker == 0xDA:  # SOS: the segment, then the scan data verbatim to the end (never parsed: entropy bytes
            if pos + 2 > end:  # look like markers but are not)
                raise _jpeg_refused()
            size = int.from_bytes(raw[pos:pos + 2], "big")
            if size < 2 or pos + size > end:
                raise _jpeg_refused()
            rest = raw[pos + size:]
            if b"\xFF\xD9" not in rest:  # truncated: no end of image
                raise _jpeg_refused()
            return bytes(out) + b"\xFF\xDA" + raw[pos:pos + size] + rest
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:  # standalone, no length
            out += b"\xFF" + bytes((marker,))
            continue
        if pos + 2 > end:
            raise _jpeg_refused()
        size = int.from_bytes(raw[pos:pos + 2], "big")
        if size < 2 or pos + size > end:
            raise _jpeg_refused()
        if marker != 0xE1:  # every segment but APP1 is kept
            out += b"\xFF" + bytes((marker,)) + raw[pos:pos + size]
        pos += size
    raise _jpeg_refused()  # ended with no image data


PNG_TEXT_CHUNKS = (b"eXIf", b"tEXt", b"zTXt", b"iTXt")


def strip_png_metadata(data: bytes | bytearray) -> bytes:
    """The PNG without its text and Exif chunks (where a photo was taken can hide there); every other
    byte is kept. A tail that is not whole chunks is kept as it is."""
    raw = bytes(data)
    if raw[:8] != PNG_MAGIC:
        return raw
    out, pos, end = bytearray(raw[:8]), 8, len(raw)
    while pos < end:
        if pos + 8 > end:
            out += raw[pos:]
            break
        size = int.from_bytes(raw[pos:pos + 4], "big")
        if pos + 12 + size > end:
            out += raw[pos:]
            break
        if raw[pos + 4:pos + 8] not in PNG_TEXT_CHUNKS:
            out += raw[pos:pos + 12 + size]
        pos += 12 + size
    return bytes(out)


def _empty() -> Refusal:
    log.warning("file_empty: the file holds nothing")
    return Refusal(say("file_empty"), "file_empty")


def prepare_file(data: bytes | bytearray, *, csv: bool = False, name: str | None = None) -> tuple[str, bytes]:
    """Bytes from outside, made storable: the type its first bytes name, EXIF gone from a JPEG and text chunks
    gone from a PNG, a PDF with active
    content refused. A file of no bytes is refused as empty; the store's size cap applies (the upload route already
    capped the body while reading it). With `csv`, bytes whose first bytes name no PDF, PNG or JPEG are held as
    `text/csv`, unchanged, when they read as CSV text (`is_csv`), or when the file's `name` ends in `.csv` and the
    bytes are UTF-8 text (`csv_name_text`): a CSV of one column has no comma. Such a `.csv` file holding only blank
    space is refused as empty; any other such bytes are refused naming all four types."""
    if not isinstance(data, (bytes, bytearray)):
        log.warning("file_not_bytes: data must be bytes, not %s", type(data).__name__)
        raise Refusal(say("file_not_bytes"), "file_not_bytes")
    raw = bytes(data)
    if not raw:
        raise _empty()
    if len(raw) > MAX_SIZE:
        log.warning("file_size_refused: size=%d; allowed=1..%d bytes", len(raw), MAX_SIZE)
        raise Refusal(say("file_size_refused"), "file_size_refused")
    if csv:
        try:
            media = sniff_media_type(raw)
        except Refusal:
            if is_csv(raw):
                return CSV_TYPE, raw
            text = csv_name_text(raw) if is_csv_name(name) else None
            if text is not None:
                if not text.strip():
                    raise _empty() from None
                return CSV_TYPE, raw
            log.warning("file_type_refused: the bytes name no held type")
            raise Refusal(CSV_REFUSED_TEXT, "file_type_refused") from None
    else:
        media = sniff_media_type(raw)
    if media == PDF_TYPE:
        check_pdf(raw)
        return media, raw
    if media == JPEG_TYPE:
        return media, strip_jpeg_metadata(raw)
    if media == PNG_TYPE:
        return media, strip_png_metadata(raw)
    return media, raw


# --- put and get ---------------------------------------------------------------------------------------------------

def lock_bytes(conn: Connection, sha256: str) -> None:
    """One lock per stored bytes in these books, held to the end of the transaction: a put and the retention job
    never act on the same bytes at once."""
    key = int.from_bytes(bytes.fromhex(sha256)[:4], "big", signed=True)
    dialect.advisory_lock(conn, key, LOCK_CLASS)


def _render_inputs(value, path: str = "render_inputs") -> None:
    def check(value, safe_path: str) -> None:
        if not isinstance(value, dict):
            log.warning("render_inputs_shape: %s must be a mapping, not %s", safe_path, type(value).__name__)
            raise Refusal(say("render_inputs_shape"), "render_inputs_shape")
        for k, v in value.items():
            child = f"{safe_path}.<key>"
            if not isinstance(k, str):
                log.warning("render_inputs_shape: %s key is not text: %s", child, type(k).__name__)
                raise Refusal(say("render_inputs_shape"), "render_inputs_shape")
            if isinstance(v, dict):
                check(v, child)
            elif not isinstance(v, str):
                log.warning("render_inputs_shape: %s must be text or a mapping, not %s", child, type(v).__name__)
                raise Refusal(say("render_inputs_shape"), "render_inputs_shape")

    check(value, "render_inputs" if path == "render_inputs" else "<key>")


def put(ctx: Ctx, data: bytes, media_type: str, document: tuple[str, str], *,
        render_inputs: dict | None = None) -> str:
    """Store the bytes of a document's file and return its row's id; the same bytes for the same document return
    the existing row. Runs in the caller's transaction: the row commits with it, after the file reached the disk."""
    if not isinstance(data, (bytes, bytearray)):
        log.warning("file_not_bytes: data must be bytes, not %s", type(data).__name__)
        raise Refusal(say("file_not_bytes"), "file_not_bytes")
    feedback_file = isinstance(document, tuple) and len(document) == 2 and document[0] == FEEDBACK_VOUCHER
    if (media_type not in MEDIA_TYPES or feedback_file) and not (feedback_file and media_type == FEEDBACK_TYPE):
        log.warning("file_type_refused: media_type=<key>; supported=%s", ", ".join(MEDIA_TYPES))
        raise Refusal(TYPE_REFUSED_TEXT, "file_type_refused")
    if not 0 < len(data) <= MAX_SIZE:
        log.warning("file_size_refused: size=%d; allowed=1..%d bytes", len(data), MAX_SIZE)
        raise Refusal(say("file_size_refused"), "file_size_refused")
    # The first bytes decide the type: when they name a supported type that differs from the declared one,
    # the declared type is refused. Bytes naming no supported type stay storable as before (the size test
    # stores % bytes as PDF); the upload path already refuses them via prepare_file.
    _head = bytes(data[:64])
    if _head[:8] == PNG_MAGIC:
        _named = PNG_TYPE
    elif len(_head) >= 3 and _head[0] == 0xFF and _head[1] == 0xD8 and _head[2] == 0xFF:
        _named = JPEG_TYPE
    elif _head.lstrip(PDF_LEADING)[:5] == PDF_MAGIC:
        _named = PDF_TYPE
    else:
        _named = None
    if _named is not None and _named != media_type:
        log.warning("file_type_refused: the declared type is not the type the first bytes name")
        raise Refusal(TYPE_REFUSED_TEXT, "file_type_refused")
    if (not isinstance(document, tuple) or len(document) != 2 or not all(isinstance(x, str) and x for x in document)
            or len(document[0]) > 40 or len(document[1]) > 36):
        log.warning("file_document: document=<key> must be a pair of bounded nonempty strings; received %s", type(document).__name__)
        raise Refusal(say("file_document"), "file_document")
    if render_inputs is not None:
        _render_inputs(render_inputs)
    data = bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    voucher_type, voucher_id = document
    lock_bytes(ctx.conn, sha)
    same = ctx.conn.execute(select(m.file_object.c.id).where(
        m.file_object.c.company_id == ctx.company_id, m.file_object.c.voucher_type == voucher_type,
        m.file_object.c.voucher_id == voucher_id, m.file_object.c.sha256 == sha)).scalar()
    if same:
        return same
    try:
        root = _ensure_root(ctx.conn)
        path = file_path(root, ctx.company_id, sha)
        if not _intact(path, sha, len(data)):  # stored once; a damaged copy is written again
            _make_dirs(path.parent)
            _write_durably(path, data)
        _sync_path(path)  # a copy an interrupted put left is made durable too, before any row names it
    except OSError as exc:
        log.warning("file_not_saved: path=<key>; %s", type(exc).__name__)
        raise Refusal(say("file_not_saved"), "file_not_saved") from None
    fault("before_insert")
    fid = new_id()
    ctx.conn.execute(m.file_object.insert().values(
        id=fid, company_id=ctx.company_id, sha256=sha, size=len(data), media_type=media_type,
        voucher_type=voucher_type, voucher_id=voucher_id, created_at=now(), retention_until=None,
        render_inputs=None if render_inputs is None else _canonical(render_inputs)))
    return fid


def _intact(path: Path, sha256: str, size: int) -> bool:
    try:
        data = path.read_bytes()
    except OSError:
        return False
    return len(data) == size and hashlib.sha256(data).hexdigest() == sha256


def row(ctx: Ctx, file_id: str) -> dict:
    """The company's file row, or a refusal; another company's file is never found."""
    r = ctx.conn.execute(select(m.file_object).where(m.file_object.c.id == file_id,
                                                     m.file_object.c.company_id == ctx.company_id)).mappings().first()
    if r is None:
        log.warning("file_not_found: company_id=<key>; file_id=<key>")
        raise Refusal(say("file_not_found"), "file_not_found")
    return dict(r)


def get(ctx: Ctx, file_id: str) -> bytes:
    """The file's bytes, only while their sha256 and size still match the row."""
    r = row(ctx, file_id)
    path = file_path(root_dir(ctx.conn), r["company_id"], r["sha256"])
    try:
        data = path.read_bytes()
    except OSError as exc:
        log.warning("file_altered: path=<key>; %s", type(exc).__name__)
        raise Refusal(say("file_altered"), "file_altered") from None
    if len(data) != r["size"] or hashlib.sha256(data).hexdigest() != r["sha256"]:
        log.warning("file_altered: path=<key>; size or sha256 mismatch")
        raise Refusal(say("file_altered"), "file_altered")
    return data


def named(conn: Connection, sha256: str) -> bool:
    """Whether any row in these books, of any company, still names the bytes."""
    return conn.execute(select(func.count()).select_from(m.file_object)
                        .where(m.file_object.c.sha256 == sha256)).scalar() > 0


def _unlink(path: Path) -> bool:
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    _sync_dir(path.parent)
    return True


# --- backup and restore of the files -------------------------------------------------------------------------------

RESTORE_MARKER = "RESTORE.json"
RESTORE_PREFIX = ".restore-"
MARK_AGE = dt.timedelta(hours=1)


class FileCheckFailed(Exception):
    """A file a backup or restore needs is missing, or differs from its row."""


def referenced(rows: list[dict]) -> list[tuple[str, str, int]]:
    """Each stored file the rows name, once: (company, sha256, size)."""
    return sorted({(r["company_id"], r["sha256"], int(r["size"])) for r in rows})


def _inside(path: Path, within: Path) -> None:
    """Refuse a source that is a symlink, or that resolves outside `within` (a folder link included)."""
    if (within.is_symlink() or path.is_symlink()
            or not os.path.realpath(path).startswith(os.path.realpath(within) + os.sep)):
        raise FileCheckFailed(f"the stored file {path.parent.parent.name}/{path.name} is not a plain file inside "
                              "its folder")


def _copy_checked(src: Path, dest: Path, sha256: str, size: int, within: Path) -> None:
    _inside(src, within)
    try:
        data = src.read_bytes()
    except OSError:
        raise FileCheckFailed(f"the stored file {dest.parent.parent.name}/{sha256} is missing") from None
    if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
        raise FileCheckFailed(f"the stored file {dest.parent.parent.name}/{sha256} differs from its row")
    _make_dirs(dest.parent)  # made from the nearest existing folder down, never above it
    with open(dest, "xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if not _intact(dest, sha256, size):
        raise FileCheckFailed(f"the copy of {dest.parent.parent.name}/{sha256} differs from its row")


def back_up(source_root: Path, rows: list[dict], dest: Path) -> int:
    """Copy every file the rows name into `dest`, each copy checked against its row; returns how many."""
    refs = referenced(rows)
    for company, sha, size in refs:
        _copy_checked(file_path(source_root, company, sha), file_path(dest, company, sha), sha, size, source_root)
    return len(refs)


def server_identity(conn: Connection) -> str:
    """This books server's own identity, never a host name: the PostgreSQL
    system identifier, or the SQLite books file's resolved path."""
    return dialect.server_identity(conn)


def _lock_marker(path: Path, blocking: bool = False):
    """An exclusive lock on a restore marker, held while the returned descriptor is open; None when another holds it."""
    import fcntl

    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


class RestoreFiles:
    """A restore's files: checked in the backup, staged beside the roots under a marker this restore holds locked,
    published as the new database's root by one rename that never replaces a root, and unmarked once the database
    is published. The live books' root is never written."""

    def __init__(self, backup_files: Path, rows: list[dict], database: str, books: str):
        self.source, self.refs, self.database, self.books = backup_files, referenced(rows), database, books
        self.staging: Path | None = None
        self.root: Path | None = None
        self._fd = None

    def check_backup(self) -> None:
        """Every file the restored rows name is in the backup, whole: else nothing is staged."""
        for company, sha, size in self.refs:
            _inside(file_path(self.source, company, sha), self.source)
            if not _intact(file_path(self.source, company, sha), sha, size):
                raise FileCheckFailed(f"the backup's file {company}/{sha} is missing or differs from its row")

    def stage(self, server: str, restore_id: str) -> None:
        base = files_dir()
        problem = _home_problem()  # restore is the operator's command: the paths go in its refusal
        if problem:
            raise FileCheckFailed(problem)
        _make_dirs(base)
        _sync_path(base)  # a files folder or home an interrupted restore left behind is made durable too
        target = base / root_name(self.database)
        if target.exists():
            raise FileCheckFailed(f"files/{target.name} already exists; restore never writes over a root")
        self.staging = base / f"{RESTORE_PREFIX}{new_id()}"
        self.staging.mkdir()
        _sync_dir(base)
        marker = self.staging / RESTORE_MARKER
        _write_durably(marker, (_canonical({"database": self.database, "format": 1, "restore_id": restore_id,
                                            "system_identifier": server}) + "\n").encode("utf-8"))
        self._fd = _lock_marker(marker, blocking=True)
        for company, sha, size in self.refs:
            dest = file_path(self.staging, company, sha)
            _make_dirs(dest.parent)
            _copy_checked(file_path(self.source, company, sha), dest, sha, size, self.source)
            _sync_dir(dest.parent)
        _write_durably(self.staging / ROOT_MARKER, _marker(self.books, self.database))
        fault("restore_files_staged")

    def publish(self) -> None:
        base = files_dir()
        target = base / root_name(self.database)
        if target.exists():  # a rename onto a folder that holds anything fails; onto none, it never replaces
            raise FileCheckFailed(f"files/{target.name} already exists; restore never writes over a root")
        os.rename(self.staging, target)
        _sync_dir(base)
        self.root, self.staging = target, None
        fault("restore_files_published")

    def finish(self) -> None:
        """The database is published: the root is an ordinary root from now on."""
        if self.root is not None:
            _unlink(self.root / RESTORE_MARKER)
        self.release()

    def abandon(self) -> None:
        """The restore failed for certain: remove what it staged or published, which it alone holds."""
        import shutil

        for folder in (self.staging, self.root):
            if folder is not None and folder.exists():
                shutil.rmtree(folder)
                _sync_dir(folder.parent)
        self.staging = self.root = None
        self.release()

    def release(self) -> None:
        """Let go of the marker's lock (the process ending does the same)."""
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


def _restore_mark(folder: Path) -> dict | None:
    try:
        doc = json.loads((folder / RESTORE_MARKER).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or set(doc) != {"database", "format", "restore_id", "system_identifier"}:
        return None
    return doc


def database_of(root: Path) -> str | None:
    """The database name a root's folder encodes, or None for a folder the engine did not name."""
    if not root.name.startswith("db-"):
        return None
    try:
        return bytes.fromhex(root.name[3:]).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None


def clean_restore_marks(server: str, database_exists) -> dict:
    """Remove only what one of this server's own restores marked and is provably no longer running: a marked staging
    folder, or a marked root whose database does not exist on this server; a marked root whose database exists only
    loses its marker. A root without a marker is never removed; those whose database is not on this server are
    reported. `database_exists(name)` asks the server at that moment: a list read earlier could miss a restore that
    published its database since."""
    import shutil

    base = files_dir()
    out = {"removed": [], "unmarked": [], "roots_without_database": []}
    if not base.is_dir():
        return out
    cutoff = (now() - MARK_AGE).timestamp()
    for folder in sorted(base.iterdir()):
        if not folder.is_dir() or not (folder.name.startswith(RESTORE_PREFIX) or folder.name.startswith("db-")):
            continue
        marker = folder / RESTORE_MARKER
        if not marker.exists():
            db = database_of(folder)
            if db is not None and not database_exists(db):
                out["roots_without_database"].append(folder.name)
            continue
        doc = _restore_mark(folder)
        try:
            old = marker.stat().st_mtime < cutoff
            fd = _lock_marker(marker) if doc and doc["system_identifier"] == server and old else None
        except FileNotFoundError:  # its restore finished meanwhile
            continue
        if fd is None:  # not this server's, too new, or its restore still holds the lock
            continue
        try:
            fault("cleanup_after_lock")
            # under the lock, the marker must still be the one read, and the server is asked afresh: a restore that
            # published and finished since the first look has removed its marker or made its database exist
            held, now_there = os.fstat(fd), (marker.stat() if marker.exists() else None)
            if (now_there is None or (held.st_ino, held.st_dev) != (now_there.st_ino, now_there.st_dev)
                    or _restore_mark(folder) != doc):
                continue
            if folder.name.startswith("db-") and database_exists(database_of(folder)):
                _unlink(marker)
                out["unmarked"].append(folder.name)
            else:
                shutil.rmtree(folder)
                _sync_dir(base)
                out["removed"].append(folder.name)
        finally:
            os.close(fd)
    return out


def check_restored(root: Path, rows: list[dict]) -> list[str]:
    """What is wrong with a restored root's files against its rows; empty when every file is whole."""
    return [f"the file {company}/{sha} is missing or differs from its row" for company, sha, size in referenced(rows)
            if not _intact(file_path(root, company, sha), sha, size)]
