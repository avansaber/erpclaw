"""Fresh books at the newest revision hold both people triggers."""
from __future__ import annotations

from sqlalchemy import text

from erpclaw_core.migrate import applied_core_revision, core_head
import pytest


@pytest.mark.postgres_only("database triggers")
def test_fresh_books_hold_both_people_triggers(engine):
    assert core_head() >= "0032"
    with engine.connect() as conn:
        assert applied_core_revision(conn) == core_head()
        triggers = set(conn.execute(text(
            "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")).scalars())
        assert "person_must_be_person" in triggers
        assert "person_grant_limited" in triggers
        funcs = set(conn.execute(text(
            "SELECT proname FROM pg_proc JOIN pg_namespace ON pg_namespace.oid = pronamespace "
            "WHERE nspname = current_schema() AND proname LIKE 'erpclaw%'")).scalars())
        assert "erpclaw_person_must_be_person" in funcs
        assert "erpclaw_person_grant_limited" in funcs
