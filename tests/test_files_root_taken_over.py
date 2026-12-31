"""Books restored under another database name: the files folder that a person copied to the new name is taken over.

The folder keeps the marker of the database it was made for. When the folder has the name of this database, and its
marker holds the identity of these books, the books write their own name into the marker and start. Another identity
is refused, and its marker is left as it is."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from erpclaw_core import files
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.db import books_id
from erpclaw_core.files import FilesRefused

PDF = b"%PDF-1.7\n" + b"stored invoice bytes\n" * 40
OTHER_BOOKS = "00000000-0000-4000-8000-000000000000"


def _put(engine, data=PDF, number="inv-0001") -> str:
    with engine.begin() as conn:
        return files.put(company_ctx(conn), data, "application/pdf", ("sales_invoice", number))


def _get(engine, fid) -> bytes:
    with engine.connect() as conn:
        return files.get(company_ctx(conn), fid)


def _root(engine) -> Path:
    with engine.connect() as conn:
        return files.root_dir(conn)


def _names(engine) -> tuple[str, str]:
    with engine.connect() as conn:
        return books_id(conn), files.database_name(conn)


def _marker(root: Path) -> dict:
    return json.loads((root / files.ROOT_MARKER).read_text())


def _as_copied_from(engine, name: str, books: str | None = None) -> None:
    """The folder as a copy of a backup leaves it at the new name: the marker of the database it came from."""
    ident, _ = _names(engine)
    (_root(engine) / files.ROOT_MARKER).write_bytes(files._marker(books or ident, name))


def test_a_folder_copied_to_the_new_name_starts_and_takes_the_new_name(engine):
    fid = _put(engine)
    ident, database = _names(engine)
    _as_copied_from(engine, "books_before_the_restore")
    files.check_root(engine)  # on the base: "The books were renamed from ... to ...; rename the files folder"
    assert _marker(_root(engine)) == {"books_id": ident, "database": database, "format": 1}
    assert _get(engine, fid) == PDF
    files.check_root(engine)  # and starts again, with nothing to take over


def test_a_new_file_goes_into_a_folder_that_has_the_older_name(engine):
    _put(engine)
    _as_copied_from(engine, "books_before_the_restore")
    second = _put(engine, data=PDF + b"more\n", number="inv-0002")
    assert _get(engine, second) == PDF + b"more\n"
    assert _marker(_root(engine))["database"] == _names(engine)[1]


def test_a_folder_of_other_books_is_refused_and_its_marker_stays(engine):
    _put(engine)
    _as_copied_from(engine, "books_before_the_restore", books=OTHER_BOOKS)
    before = (_root(engine) / files.ROOT_MARKER).read_bytes()
    with pytest.raises(FilesRefused, match="belong to other books"):
        files.check_root(engine)
    with engine.begin() as conn, pytest.raises(Refusal) as e:
        files.put(company_ctx(conn), PDF, "application/pdf", ("sales_invoice", "inv-0003"))
    assert e.value.code == "files_not_these_books"
    assert (_root(engine) / files.ROOT_MARKER).read_bytes() == before


def test_the_same_restore_done_twice_starts_each_time(engine):
    fid = _put(engine)
    ident, database = _names(engine)
    for older in ("books_before_the_restore", "books_before_the_restore", "an_even_older_name"):
        _as_copied_from(engine, older)  # the backup's folder copied again over the new name
        files.check_root(engine)
        assert _marker(_root(engine)) == {"books_id": ident, "database": database, "format": 1}
        assert _get(engine, fid) == PDF


def test_a_folder_that_is_not_at_the_new_name_is_named_with_the_copy_to_make(engine):
    _put(engine)
    root = _root(engine)
    _, database = _names(engine)
    older = root.with_name(files.root_name("books_before_the_restore"))
    root.rename(older)
    _as_copied_from_path = older / files.ROOT_MARKER
    _as_copied_from_path.write_bytes(files._marker(_names(engine)[0], "books_before_the_restore"))
    with pytest.raises(FilesRefused) as e:
        files.check_root(engine)
    text = str(e.value)
    assert f"are not in files/{root.name}" in text and f"the database named {database}" in text
    assert f"They are in files/{older.name}" in text and f"Copy that folder to files/{root.name}" in text
    assert not root.exists()  # nothing was moved or made


def _as_second_database(engine, monkeypatch, name: str) -> Path:
    """A second database of the same books, restored from the same backup, whose folder is a link to the folder of
    the first one: the two would share one folder."""
    first = _root(engine)
    monkeypatch.setattr(files, "database_name", lambda conn: name)  # `monkeypatch` is a context here
    link = files.files_dir() / files.root_name(name)
    link.symlink_to(first, target_is_directory=True)
    return link


def test_a_folder_that_is_a_link_to_the_folder_of_another_database_is_refused(engine, monkeypatch):
    fid = _put(engine)
    first = _root(engine)
    before = (first / files.ROOT_MARKER).read_bytes()
    with monkeypatch.context() as second:
        _as_second_database(engine, second, "books_restored_beside")
        with pytest.raises(FilesRefused, match="Each database needs its own copy of the folder"):
            files.check_root(engine)  # on the earlier code the marker was rewritten and both started
        with engine.begin() as conn, pytest.raises(Refusal) as e:
            files.put(company_ctx(conn), PDF + b"second\n", "application/pdf", ("sales_invoice", "inv-0009"))
        assert e.value.code == "files_not_these_books"
    assert (first / files.ROOT_MARKER).read_bytes() == before  # the marker stays
    files.check_root(engine)  # the first books start as before
    # the owner's retention job of the first books, on a later day, keeps what the first books' rows name
    for path in first.rglob("*"):
        if path.is_file():
            os.utime(path, (1_000_000_000, 1_000_000_000))
    from erpclaw_core import retention
    retention.retire(engine)
    assert _get(engine, fid) == PDF


def test_a_folder_that_the_folder_of_the_database_in_its_marker_links_to_is_refused(engine):
    """The folder is a real one at this database's name, its marker names an older database, and the older
    database's own folder is a link to it: the two databases would share it."""
    fid = _put(engine)
    ident, database = _names(engine)
    root = _root(engine)
    _as_copied_from(engine, "books_before_the_restore")
    (files.files_dir() / files.root_name("books_before_the_restore")).symlink_to(root.name, target_is_directory=True)
    with pytest.raises(FilesRefused, match="share it"):
        files.check_root(engine)
    assert _marker(root) == {"books_id": ident, "database": "books_before_the_restore", "format": 1}
    assert _get(engine, fid) == PDF


def test_a_missing_folder_with_no_copy_in_the_files_folder_says_which_folder_to_copy(engine):
    _put(engine)
    root = _root(engine)
    import shutil
    shutil.rmtree(root)  # a new computer: the files folder of the backup is not in place yet
    with pytest.raises(FilesRefused) as e:
        files.check_root(engine)
    assert f"are not in files/{root.name}" in str(e.value)
    assert "copy the db- folder from the files folder of your backup there" in str(e.value)
