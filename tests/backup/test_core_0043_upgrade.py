"""Core 0043 gives each account the account it is merged into.

Books with postings upgrade: every account gets a null `merged_into_id`, every other column of every row and
every other table keeps its values, and the chain verifies. Books that hold a merged account back up and restore
equal.
"""
from __future__ import annotations

from alembic import command
from sqlalchemy import inspect

from backup_support import open_target, pg_new, snapshot  # noqa: F401 (fixture)
from erpclaw_core import backup as bk, door, ledger
from erpclaw_core.common import company_ctx
from erpclaw_core.migrate import applied_revisions, config, upgrade


def _done(engine, action, fields) -> dict:
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def _account_columns(conn) -> set[str]:
    return {c["name"] for c in inspect(conn).get_columns("account")}


def test_books_with_postings_upgrade_with_no_account_merged(engine):
    with engine.begin() as conn:
        command.downgrade(config(conn), "core@0042")
    with engine.connect() as conn:
        assert "0043" not in applied_revisions(conn)
        assert "merged_into_id" not in _account_columns(conn)
    before = snapshot(engine)
    assert before["posting"], "the books hold postings"
    with engine.begin() as conn:
        upgrade(conn, "0043")
    after = snapshot(engine)
    with engine.connect() as conn:
        assert "0043" in applied_revisions(conn)
        assert ledger.verify_chain(conn, company_ctx(conn).company_id) is None
    assert all(row.pop("merged_into_id") is None for row in after["account"])
    after["alembic_version"] = before["alembic_version"]
    assert after == before


def test_a_backup_of_books_with_a_merged_account_restores_equal(engine, tmp_path, pg_new):  # noqa: F811
    for number, name in (("6020", "Travel"), ("6030", "Supplies")):
        _done(engine, "add_account", {"name": name, "parent": "6000", "number": number})
    for number, amount in (("6020", "450.00"), ("6030", "120.00")):
        _done(engine, "record_journal", {"date": "2026-10-20", "lines": [
            {"account": number, "debit": amount}, {"account": "1100", "credit": amount}]})
    _done(engine, "merge_accounts", {"source": "6020", "target": "6030"})
    bk.backup(engine, tmp_path / "b")
    target = pg_new()
    bk.restore(tmp_path / "b", target)
    restored = open_target(target)
    try:
        assert snapshot(restored) == snapshot(engine)
        merged = [row for row in snapshot(restored)["account"] if row["merged_into_id"] is not None]
        assert [row["number"] for row in merged] == ["6020"]
    finally:
        restored.dispose()
