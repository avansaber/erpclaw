"""Books upgrade through the tag-codes core revision, and back up and restore with codes.

The revision below is read from the migration file itself (`*_s2c_tag_codes.py`), never a literal: the merge
renames the file to the next free number, and the pre-change schema is its `down_revision`.
"""
from __future__ import annotations

import re

from alembic.script import ScriptDirectory
from sqlalchemy import select

from backup_support import open_target, pg_new, snapshot, upgradeable_books  # noqa: F401 (a fixture)
from erpclaw_core import backup as bk, backup_reflect as br, ledger, restore_upgrade as ru
from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.migrate import CORE_VERSIONS, applied_revisions, config, core_head, upgrade
from erpclaw_core.plugins import check_installed


def _s2c_revisions() -> tuple[str, str]:
    """This part's core revision and its parent, from the migration file's own headers."""
    [path] = sorted(CORE_VERSIONS.glob("*_s2c_tag_codes.py"))
    text = path.read_text()
    rev = re.search(r"^revision = '([0-9a-z_]+)'", text, re.M).group(1)
    down = re.search(r"^down_revision = '([0-9a-z_]+)'", text, re.M).group(1)
    return rev, down


def _approve(engine, owner, action, fields):
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _tag_fixture(engine, owner, coded: bool) -> None:
    """Two kinds, three values (one frozen) and a tagged posting, through the door."""
    def maybe(v):
        return {"code": v} if coded else {}
    _approve(engine, owner, "add_dimension_kind", {"name": "Department", **maybe("DEPT")})
    _approve(engine, owner, "add_dimension_kind", {"name": "Project"})
    _approve(engine, owner, "add_dimension_value",
             {"kind": "Department", "name": "Sales", **maybe("D01")})
    _approve(engine, owner, "add_dimension_value",
             {"kind": "Department", "name": "Ops", **maybe("D02")})
    _approve(engine, owner, "freeze_dimension_value", {"kind": "Department", "value": "Ops"})
    _approve(engine, owner, "add_dimension_value", {"kind": "Project", "name": "Harbor"})
    _approve(engine, owner, "record_journal", {
        "date": "2026-10-15", "memo": "Tagged",
        "lines": [{"account": "1100", "debit": "500.00", "credit": None,
                   "dimensions": {"Department": "Sales"}},
                  {"account": "4100", "debit": None, "credit": "500.00",
                   "dimensions": {"Department": "Sales"}}]})


def test_books_with_kinds_values_and_a_tagged_posting_upgrade(engine):
    rev, down = _s2c_revisions()
    owner = door.person(engine)
    _tag_fixture(engine, owner, coded=False)
    listed_before = door.act(engine, "list_dimensions", {}, owner)
    assert listed_before["kind"] == "read", listed_before
    heads = br.chains()[1]
    upgradeable_books(engine, down, heads["sales"][0], heads["stock"][0])
    before = snapshot(engine)
    assert len(before["dimension_type"]) == 2
    assert len(before["dimension_value"]) == 3
    assert {row["frozen"] for row in before["dimension_value"]} == {True, False}
    with engine.begin() as conn:
        upgrade(conn, rev)
    with engine.connect() as conn:
        assert rev in applied_revisions(conn)
    after = snapshot(engine)
    for name, rows in before.items():
        if name in ("alembic_version", "plugin_install"):
            continue
        assert len(after[name]) == len(rows), name
        # Every original column, including every amount, kept byte for byte.
        assert [{k: row[k] for k in old} for old, row in zip(rows, after[name])] == rows, name
    # The new columns: every code is null.
    assert [row["code"] for row in after["dimension_type"]] == [None, None]
    assert [row["code"] for row in after["dimension_value"]] == [None, None, None]
    # The chain verifies on every company, and the list answers as before.
    with engine.connect() as conn:
        for cid in conn.execute(select(m.company.c.id)).scalars():
            assert ledger.verify_chain(conn, cid) is None, cid
    with engine.begin() as conn:
        upgrade(conn, core_head())
    listed_after = door.act(engine, "list_dimensions", {}, owner)
    assert listed_after["text"] == listed_before["text"]
    assert listed_after["data"] == listed_before["data"]


def test_tag_codes_leave_one_core_head():
    scripts = ScriptDirectory.from_config(config(plugins=False))
    assert scripts.get_heads() == [core_head()]
    rev, _ = _s2c_revisions()
    assert rev in {script.revision for script in scripts.walk_revisions()}


def test_a_backup_with_tag_codes_restores_equal(engine, tmp_path, pg_new):
    owner = door.person(engine)
    _tag_fixture(engine, owner, coded=True)
    listed = door.act(engine, "list_dimensions", {}, owner)
    assert "DEPT Department" in listed["text"] and "D01 Sales" in listed["text"]
    br.backup(engine, tmp_path / "b")
    target = pg_new()
    result = ru.restore(tmp_path / "b", target)
    assert result.recorded == result.migrated
    restored = open_target(target)
    try:
        assert bk.book_diff(engine, restored) == []
        check_installed(restored)
    finally:
        restored.dispose()
