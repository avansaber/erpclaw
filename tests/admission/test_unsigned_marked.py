"""An unsigned outside app runs only in demo books in the direct download.

Check 1 with only the signature step skipped admits the candidate as data;
the approved-folder load then checks that the books were made as demo books,
and the build, again. A test or demo mark alone does not do. Once unsigned
code has run in a process, that process refuses every set of books it is
asked to open that was not made as demo books.
"""

from __future__ import annotations

import sys

import pytest
from sqlalchemy import select

from approved import _cleanup_modules, assert_left_out, engine_url, loading, plant_approval, plant_folder
from erpclaw_core import demo_books, door, models as m, plugins
from erpclaw_core.app_signature import signature_id
from erpclaw_core.db import DEMO_MARK, EVAL_MARK, demo_from_birth, make_engine, owner
from erpclaw_core.plugins import BooksRefused, PluginRefused
from erpclaw_core.setup import create_own_books

from wheels import NAME, build_wheel

PINNED = "This ERPClaw ran an app that is not signed, so it opens only demo books."
LEFT_OUT = "it is not signed, so it runs only in demo books."


def _own_books(other_database):
    fresh = make_engine(other_database)
    create_own_books(fresh)
    return fresh


def _demo_books(other_database):
    fresh = make_engine(other_database)
    create_own_books(fresh, demo=True)
    with fresh.connect() as conn:
        assert demo_from_birth(conn)
    return fresh


def test_an_unsigned_app_is_refused_on_real_books(engine, tmp_path, monkeypatch, other_database):
    """Check 1 without a signature still checks the wheel as data; the load
    refuses it on unmarked books, and an invalid signature refuses even on
    marked books."""
    from erpclaw_core.admission import check_unsigned_wheel

    root, folder, fields, private, _s, _sig = plant_folder(tmp_path, monkeypatch, unsigned=True)
    wheel = build_wheel(tmp_path / "unsigned.whl")
    checked = check_unsigned_wheel(wheel)
    assert (checked.name, checked.distribution) == (NAME, "tip-jar")

    fresh = _own_books(other_database)
    try:
        plant_approval(fresh, fields)
        assert_left_out(monkeypatch, root, engine_url(fresh), "it is not signed")
    finally:
        fresh.dispose()

    # An invalid signature is not "no signature": refused on marked books too.
    root2, folder2, fields2, private2, statement2, signature2 = plant_folder(tmp_path, monkeypatch)
    bad = b"\x00" * 64
    (folder2 / "erpclaw-signature.bin").write_bytes(bad)
    fields2 = {**fields2, "signature_id": signature_id(bad)}
    plant_approval(engine, fields2)
    assert_left_out(monkeypatch, root2, engine_url(engine), "signature")


def test_an_unsigned_app_runs_on_marked_books(engine, tmp_path, monkeypatch, other_database):
    """Books that were not made as demo books keep an unsigned app out with either mark added
    later and its approval row; books made as demo books admit it with every other check live,
    and the process flag records that unsigned code ran."""
    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch, unsigned=True)
    plant_approval(engine, fields)
    with engine.connect() as conn:
        assert DEMO_MARK in set(conn.execute(select(owner.c.mark)).scalars())
        assert not demo_from_birth(conn)
    assert_left_out(monkeypatch, root, engine_url(engine), LEFT_OUT)
    assert plugins.unsigned_loaded() is False

    with engine.begin() as conn:  # the other mark in place of the demo mark
        conn.execute(owner.delete().where(owner.c.mark == DEMO_MARK))
        conn.execute(owner.insert().values(mark=EVAL_MARK))
    assert_left_out(monkeypatch, root, engine_url(engine), LEFT_OUT)
    assert plugins.unsigned_loaded() is False

    fresh = _demo_books(other_database)
    try:
        plant_approval(fresh, fields)
        with loading(monkeypatch, root, engine_url(fresh)) as registry:
            assert NAME in registry.plugins
            assert plugins.unsigned_loaded() is True
            assert plugins.signed_maker(NAME) is None
    finally:
        fresh.dispose()


def test_the_same_process_then_refuses_real_books(engine, tmp_path, monkeypatch, other_database):
    """After unsigned code ran in demo books, the same process refuses books
    that were not made as demo books, a demo mark on them too, at the door and
    at the books check, with the pinned words."""
    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch, unsigned=True)
    fresh = _demo_books(other_database)
    try:
        plant_approval(fresh, fields)
        with loading(monkeypatch, root, engine_url(fresh)) as registry:
            assert NAME in registry.plugins
            assert plugins.unsigned_loaded() is True
            door._check_start(fresh)
            with pytest.raises(door.StartRefused) as start:
                door._check_start(engine)
            assert start.value.code == "unsigned_on_real_books"
            assert str(start.value) == PINNED
            with engine.connect() as conn:
                with pytest.raises(BooksRefused) as books:
                    plugins.check_books(conn)
            assert str(books.value) == PINNED
    finally:
        fresh.dispose()


def test_the_store_build_never_admits_an_unsigned_app(engine, tmp_path, monkeypatch):
    """Marked books and a matching unsigned approval still meet the Store
    refusal before import."""
    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch, unsigned=True)
    plant_approval(engine, fields)
    with pytest.raises(PluginRefused) as raised:
        with loading(monkeypatch, root, engine_url(engine), store=True):
            pass
    assert NAME in str(raised.value)
    assert "the Store build runs only its bundled apps" in str(raised.value)
    assert NAME not in sys.modules


def test_unsigned_code_that_then_fails_the_recheck_still_taints_the_process(
        engine, tmp_path, monkeypatch, other_database):
    """Unsigned code runs at import, so a manifest mismatch refused after the
    import still leaves this process refusing real books at both guards."""
    from importlib.metadata import entry_points as real_entry_points

    from packaging.utils import canonicalize_name

    from erpclaw_core.manifest import build_record

    root, _folder, fields, _p, _s, _sig = plant_folder(
        tmp_path, monkeypatch, unsigned=True, manifest_digest="0" * 64)
    fresh = _demo_books(other_database)
    plant_approval(fresh, fields)
    bundled_eps = [ep for ep in real_entry_points(group=plugins.GROUP)
                   if ep.dist is not None and ep.dist.name
                   and canonicalize_name(ep.dist.name) in build_record().bundled]
    try:
        monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(root.resolve()))
        monkeypatch.setenv("ERPCLAW_DATABASE_URL", engine_url(fresh))
        monkeypatch.setattr(plugins, "REGISTRY", plugins.Registry())
        monkeypatch.setattr(plugins, "_loaded", False)
        monkeypatch.setattr(plugins, "entry_points", lambda group: list(bundled_eps))
        monkeypatch.setattr(plugins, "_unsigned_loaded", False, raising=False)
        monkeypatch.setattr(plugins, "_verified_signatures", {}, raising=False)
        monkeypatch.setattr(plugins, "_verified_key_ids", {}, raising=False)
        monkeypatch.setattr(plugins, "_makers", {}, raising=False)
        monkeypatch.setattr(plugins, "_revoked_apps", {}, raising=False)
        monkeypatch.setattr(plugins, "_process_approvals", (), raising=False)
        monkeypatch.setattr(plugins, "_process_marked", False, raising=False)
        monkeypatch.setattr(demo_books, "refuse_beside_real_books", lambda addresses: None)
        with pytest.raises(PluginRefused, match=NAME):
            plugins.load_plugins()
        assert NAME in sys.modules  # the unsigned code ran before the refusal
        assert plugins.unsigned_loaded() is True
        with pytest.raises(door.StartRefused) as start:
            door._check_start(engine)
        assert start.value.code == "unsigned_on_real_books"
        assert str(start.value) == PINNED
        with engine.connect() as conn:
            with pytest.raises(BooksRefused) as books:
                plugins.check_books(conn)
        assert str(books.value) == PINNED
    finally:
        fresh.dispose()
        _cleanup_modules(root.resolve())


def test_a_signed_app_on_real_books_leaves_the_flag_clear(engine, tmp_path, monkeypatch, other_database):
    """Guard: a signed app on real books loads with the unsigned flag clear,
    and those books open normally."""
    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch)
    fresh = _own_books(other_database)
    try:
        plant_approval(fresh, fields)
        with loading(monkeypatch, root, engine_url(fresh)) as registry:
            assert NAME in registry.plugins
            assert plugins.unsigned_loaded() is False
            with fresh.connect() as conn:
                plugins.check_books(conn)
    finally:
        fresh.dispose()
