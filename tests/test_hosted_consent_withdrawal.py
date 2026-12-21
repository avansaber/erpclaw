"""A person's withdrawal of a hosted-model consent leaves one audit row, and the restore's proof still holds.

The approved withdrawal turns the live consent row withdrawn, every other column as it was, and writes one audit row
with the person as actor, the action hosted_consent_withdrawn, the reason "withdrawn", the withdrawal card and the
consent it ended. A backup taken after it restores equal: the restore withdraws only the consents still live and
adds one restore row for each, and its proof counts only the rows it adds. Books at the revision before upgrade to
the withdrawal function with no row changed.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from alembic import command
from sqlalchemy import MetaData, create_engine, delete, event, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from erpclaw_core import approvals, backup as bk, db, door
from erpclaw_core import models as m
from erpclaw_core.db import DEMO_MARK, EVAL_MARK
from erpclaw_core.hosted_consent import route_for_request
from erpclaw_core.migrate import applied_revisions, config, upgrade
from erpclaw_core.plugins import REGISTRY
from test_hosted_consent_table import target  # noqa: F401  (the restore's new database)


@pytest.fixture
def real_books(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    with engine.begin() as conn:
        conn.execute(delete(db.owner).where(db.owner.c.mark.in_([DEMO_MARK, EVAL_MARK])))
    return engine


def _give_consent(engine, provider: str, model: str) -> None:
    card = approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"],
                             dict(route_for_request(provider, model, endpoint="models.example.test:443")))
    assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"


def _rows(conn, table):
    return [dict(row) for row in conn.execute(select(table)).mappings()]


def _withdrawn_rows(conn) -> list[dict]:
    return [dict(row) for row in conn.execute(select(m.audit_log).where(
        m.audit_log.c.action == "hosted_consent_withdrawn").order_by(m.audit_log.c.actor)).mappings()]


@pytest.mark.postgres_only("created databases")
def test_the_withdrawal_writes_one_audit_row_with_the_person_and_its_reason(real_books, target, tmp_path):  # noqa: F811
    _give_consent(real_books, "anthropic", "claude-sonnet-5-5")
    _give_consent(real_books, "openrouter", "qwen/qwen3.5-9b")
    with real_books.connect() as conn:
        before = {row["model_id"]: row for row in _rows(conn, m.hosted_books_consent)}
        audit_before = len(_rows(conn, m.audit_log))
    owner = door.person(real_books)
    card = door.act(real_books, "withdraw_hosted_consent", {"provider": "anthropic", "model": "claude-sonnet-5-5"},
                    owner)
    assert card["kind"] == "card", card
    assert door.approve(real_books, card["card_id"], card["digest"], owner)["kind"] == "posted"

    with real_books.connect() as conn:
        after = {row["model_id"]: row for row in _rows(conn, m.hosted_books_consent)}
        (row,) = _withdrawn_rows(conn)
        added = len(_rows(conn, m.audit_log)) - audit_before
    assert after["claude-sonnet-5-5"] == before["claude-sonnet-5-5"] | {"status": "withdrawn"}
    assert after["qwen/qwen3.5-9b"] == before["qwen/qwen3.5-9b"]
    assert (row["company_id"], row["actor"], row["document_type"], row["document_id"], row["approval_id"]) == (
        before["claude-sonnet-5-5"]["company_id"], "owner", None, before["claude-sonnet-5-5"]["operation_key"],
        card["card_id"])
    assert json.loads(row["detail"]) == {"reason": "withdrawn"}
    assert added == 2  # the card's own commit row and the withdrawal's row

    path = tmp_path / "backup"
    bk.backup(real_books, path)
    bk.restore(path, target)
    restored = create_engine(make_url(target.server_url).set(database=target.name))
    try:
        with restored.connect() as conn:
            statuses = dict(conn.execute(select(m.hosted_books_consent.c.model_id,
                                                m.hosted_books_consent.c.status)).all())
            rows = _withdrawn_rows(conn)
        assert statuses == {"claude-sonnet-5-5": "withdrawn", "qwen/qwen3.5-9b": "withdrawn"}
        assert [(r["actor"], json.loads(r["detail"]), r["document_id"]) for r in rows] == [
            ("owner", {"reason": "withdrawn"}, before["claude-sonnet-5-5"]["operation_key"]),
            ("restore", {"reason": "restore"}, before["qwen/qwen3.5-9b"]["operation_key"])]
        assert bk.verify(path, target) == []
    finally:
        restored.dispose()


def _every_row(conn) -> dict[str, list[str]]:
    schema = MetaData()
    schema.reflect(conn)
    return {t.name: sorted(repr(sorted(dict(row).items())) for row in conn.execute(select(t)).mappings())
            for t in schema.tables.values()}


@pytest.mark.postgres_only("migration history")
def test_books_with_a_live_consent_upgrade_to_the_withdrawal_function(real_books):
    """Books at the revision before have no withdrawal function. The upgrade adds it and changes no row: the live
    consent stays live, and PUBLIC may not run the function (the grants give it to the runtime role by name)."""
    _give_consent(real_books, "anthropic", "claude-sonnet-5-5")
    signature = "erpclaw_hosted_consent_withdraw(text)"
    with real_books.begin() as conn:
        command.downgrade(config(conn), "core@0048")
    with real_books.connect() as conn:
        assert "0049" not in applied_revisions(conn)
        assert conn.execute(text("SELECT to_regprocedure(:s)"), {"s": signature}).scalar() is None
        before = _every_row(conn)
    with real_books.begin() as conn:
        upgrade(conn, "0049")
    with real_books.connect() as conn:
        assert "0049" in applied_revisions(conn)
        after = _every_row(conn)
        public = conn.execute(text("SELECT has_function_privilege('public', CAST(:s AS regprocedure), 'EXECUTE')"),
                              {"s": signature}).scalar_one()
    assert public is False
    after["alembic_version"] = before["alembic_version"]
    assert after == before


@pytest.mark.postgres_only("migration history")
def test_pending_withdrawal_prevents_downgrade(real_books):
    _give_consent(real_books, "anthropic", "claude-sonnet-5-5")
    owner = door.person(real_books)
    inserted, release = Event(), Event()

    def pause_proposal(conn, cursor, statement, params, context, many):
        if statement.startswith("INSERT INTO approval "):
            inserted.set()
            assert release.wait(30)

    def downgrade():
        with real_books.begin() as conn:
            command.downgrade(config(conn), "core@0048")

    event.listen(real_books, "after_cursor_execute", pause_proposal)
    try:
        with ThreadPoolExecutor(max_workers=1) as workers:
            proposal = workers.submit(door.act, real_books, "withdraw_hosted_consent",
                                      {"provider": "anthropic", "model": "claude-sonnet-5-5"}, owner)
            try:
                assert inserted.wait(30)
                with pytest.raises(OperationalError) as blocked:
                    with real_books.begin() as conn:
                        conn.exec_driver_sql("SET LOCAL lock_timeout = '300ms'")
                        command.downgrade(config(conn), "core@0048")
                assert blocked.value.orig.sqlstate == "55P03"
            finally:
                release.set()
            card = proposal.result()
        with pytest.raises(RuntimeError, match="pending"):
            downgrade()
    finally:
        event.remove(real_books, "after_cursor_execute", pause_proposal)
    assert door.approve(real_books, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with real_books.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        with pytest.raises(RuntimeError, match="READ COMMITTED"):
            command.downgrade(config(conn), "core@0048")
    downgrade()
    refused = door.act(real_books, "withdraw_hosted_consent",
                       {"provider": "anthropic", "model": "claude-sonnet-5-5"}, owner)
    assert refused["code"] == "upgrade_needed"
