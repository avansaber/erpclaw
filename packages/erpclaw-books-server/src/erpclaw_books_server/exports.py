"""The ZIP files that export_books wrote: list them, read one back.

Plain `def` functions; the caller runs them in a worker thread. Downloads
only read: the files stay as the export wrote them (mode 0600, never
overwritten). Names are bare file names ending in `.zip`.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

from erpclaw_core import common, db, principals


def require_export(engine, person: dict) -> None:
    """Raise a refusal unless the person holds the `export` right on the company."""
    with db.read_only(engine) as conn:
        company_id = common.company_ctx(conn).company_id
        principals.require(conn, person, company_id, "export")


def _exports_dir():
    """The folder the export writes: `{data root}/exports/`."""
    return db.data_root() / "exports"


def list_exports() -> list[dict]:
    """One dict per ZIP (`name`, `size`, `modified`), newest first; `[]` when none."""
    directory = _exports_dir()
    try:
        names = os.listdir(directory)
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        if not name.endswith(".zip"):
            continue
        path = directory / name
        if path.is_symlink():
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        if not path.is_file():
            continue
        found.append((name, st))
    found.sort(key=lambda item: (-item[1].st_mtime_ns, item[0]))
    return [{"name": name,
             "size": st.st_size,
             "modified": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(timespec="seconds")}
            for name, st in found]


def read_export(name: str) -> bytes:
    """The exact bytes of one ZIP. A bad name or a missing file raises FileNotFoundError."""
    if (not isinstance(name, str) or not name or "/" in name or "\\" in name
            or ".." in name or '"' in name or not name.endswith(".zip")
            or any(ord(c) < 0x20 or ord(c) == 0x7f for c in name)):
        raise FileNotFoundError(name)
    directory = _exports_dir()
    target = (directory / name).resolve()
    if target.parent != directory.resolve() or not target.is_file():
        raise FileNotFoundError(name)
    return target.read_bytes()
