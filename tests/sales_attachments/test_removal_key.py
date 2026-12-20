"""A removal keeps its operation key on its own row, so remove_attachment finds its committed key.

The hidden attachment row carries the removal card's key (`removed_operation_key`, unique per company when
set); `remove_by_key` reads the same result back that the commit returned. The revision below is read from the
migration file itself (`*_attachment_removed_key.py`), never a literal: at merge the file is renamed to
the next free number, and the pre-change schema is its `down_revision`.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_core import attachments as core_attachments
from erpclaw_core import backup as bk
from erpclaw_core import backup_reflect as br
from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core import restore_upgrade as ru
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx
from erpclaw_core.migrate import CORE_VERSIONS, applied_revisions, upgrade
from erpclaw_core.plugins import REGISTRY, check_installed

from file_samples import PDF, PNG

BACKUP = Path(__file__).resolve().parents[1] / "backup"
sys.path.insert(0, str(BACKUP))

from backup_support import open_target, pg_new, snapshot, upgradeable_books  # noqa: F401,E402 (pg_new is a fixture)


def _revisions() -> tuple[str, str]:
    """This fix's core revision and its parent, from the migration file's own headers."""
    [path] = sorted(CORE_VERSIONS.glob("*_attachment_removed_key.py"))
    text = path.read_text()
    rev = re.search(r"^revision = '([0-9a-z_]+)'", text, re.M).group(1)
    down = re.search(r"^down_revision = '([0-9a-z_]+)'", text, re.M).group(1)
    return rev, down


def _play(eng, owner, action, fields):
    """One approved card; the tests fail otherwise."""
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _hold(eng, name, data, person="owner"):
    with eng.begin() as conn:
        return core_uploads.hold(company_ctx(conn), person, name, data)


def _invoice(eng, status=("submitted", "partly_paid", "paid")):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.status.in_(status)).order_by(t.invoice.c.number).limit(1)).mappings().one())


def _owner(eng):
    return door.person(eng)


def _removed_row(eng, inv):
    """The invoice's hidden attachment row."""
    with eng.connect() as conn:
        return dict(conn.execute(select(m.attachment).where(
            m.attachment.c.company_id == inv["company_id"], m.attachment.c.voucher_type == "sales_invoice",
            m.attachment.c.voucher_id == inv["id"], m.attachment.c.removed_at.is_not(None))).mappings().one())


def _by_key(eng, key):
    with eng.connect() as conn:
        return REGISTRY.contracts["remove_attachment"].find_by_operation_key(company_ctx(conn), key)


def test_replay_of_the_same_removal_key_returns_the_same_result_and_changes_nothing(engine):
    owner = _owner(engine)
    inv = _invoice(engine)
    _hold(engine, "contract.pdf", PDF)
    _play(engine, owner, "attach_files", {"document": inv["number"]})
    card, posted = _play(engine, owner, "remove_attachment",
                         {"document": inv["number"], "file": "contract.pdf"})
    row = _removed_row(engine, inv)
    assert row["removed_operation_key"] is not None
    found = _by_key(engine, row["removed_operation_key"])
    assert found is not None
    assert found.text == posted["text"] and found.data == posted["data"]
    again = door.approve(engine, card["card_id"], card["digest"], owner)
    assert again["kind"] == "posted" and again["data"] == posted["data"]
    assert _removed_row(engine, inv) == row


def test_remove_by_key_of_a_key_that_no_removal_used_returns_none(engine):
    assert _by_key(engine, "never-used") is None


def test_two_removals_cannot_share_one_key_within_a_company(engine):
    from sqlalchemy.exc import IntegrityError

    inv = _invoice(engine)
    first = _hold(engine, "contract.pdf", PDF)
    second = _hold(engine, "site.png", PNG)
    with engine.begin() as conn:
        core_attachments.attach(company_ctx(conn), person="owner", voucher_type="sales_invoice",
                                voucher_id=inv["id"], upload_ids=[first["id"], second["id"]])
    key = "one-key"
    with engine.begin() as conn:
        core_attachments.remove(company_ctx(conn), person="owner", voucher_type="sales_invoice",
                                voucher_id=inv["id"], name="contract.pdf", operation_key=key)
    with engine.begin() as conn, pytest.raises(IntegrityError):
        core_attachments.remove(company_ctx(conn), person="owner", voucher_type="sales_invoice",
                                voucher_id=inv["id"], name="site.png", operation_key=key)


@pytest.mark.postgres_only(reason="backup and restore run only on PostgreSQL books")
def test_a_backup_and_restore_keep_the_column_and_its_values(engine, tmp_path, pg_new):
    owner = _owner(engine)
    inv = _invoice(engine)
    _hold(engine, "contract.pdf", PDF)
    _play(engine, owner, "attach_files", {"document": inv["number"]})
    _play(engine, owner, "remove_attachment", {"document": inv["number"], "file": "contract.pdf"})
    key = _removed_row(engine, inv)["removed_operation_key"]
    assert key
    br.backup(engine, tmp_path / "b")
    target = pg_new()
    result = ru.restore(tmp_path / "b", target)
    assert result.recorded == result.migrated
    restored = open_target(target)
    try:
        assert bk.book_diff(engine, restored) == []
        check_installed(restored)
        with restored.connect() as conn:
            rows = conn.execute(select(m.attachment).where(
                m.attachment.c.removed_operation_key == key)).mappings().all()
        assert len(rows) == 1 and rows[0]["name"] == "contract.pdf"
    finally:
        restored.dispose()


@pytest.mark.postgres_only(reason="runs an old upgrade step; SQLite books start at the current head")
def test_upgrade_from_the_previous_head_adds_the_column_with_no_value_on_old_removed_rows(engine):
    rev, down = _revisions()
    owner = _owner(engine)
    inv = _invoice(engine)
    _hold(engine, "contract.pdf", PDF)
    _play(engine, owner, "attach_files", {"document": inv["number"]})
    _play(engine, owner, "remove_attachment", {"document": inv["number"], "file": "contract.pdf"})
    heads = br.chains()[1]
    upgradeable_books(engine, down, heads["sales"][0], heads["stock"][0])
    before = snapshot(engine)
    removed = [r for r in before["attachment"] if r["removed_at"] is not None]
    assert len(removed) == 1 and "removed_operation_key" not in removed[0]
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
    # The new column: no value on every row, the removed one included.
    assert [r["removed_operation_key"] for r in after["attachment"]] == [None] * len(after["attachment"])
