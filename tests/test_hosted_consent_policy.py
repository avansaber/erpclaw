"""The schema binds consent evidence to an approval and enforces withdrawal."""
from sqlalchemy import inspect


def test_consent_approval_has_a_validated_foreign_key(engine):
    with engine.connect() as conn:
        keys = inspect(conn).get_foreign_keys("hosted_books_consent")
    assert any(key["constrained_columns"] == ["approval_id"]
               and key["referred_table"] == "approval" and key["referred_columns"] == ["id"]
               for key in keys)


import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from erpclaw_core import models as m
from erpclaw_core.hosted_consent import commit_consent, live_consent
from test_hosted_consent_table import consent


@pytest.mark.parametrize("fault", ["outcome_digest", "route", "pending", "declined", "operation", "company", "card"])
def test_definer_refuses_invalid_grant(engine, fault):
    with engine.begin() as conn:
        company_id = conn.execute(select(m.company.c.id)).scalars().first()
        row = consent(company_id, conn=conn)
        approval_id = row["approval_id"]
        route = row["route_digest"]
        target = company_id
        if fault == "outcome_digest":
            conn.execute(m.operation_outcome.update().where(m.operation_outcome.c.approval_id == approval_id)
                         .values(card_digest="b" * 64))
        elif fault == "route":
            route = "b" * 64
        elif fault in ("pending", "declined"):
            conn.execute(m.approval.update().where(m.approval.c.id == approval_id).values(status=fault))
        elif fault == "operation":
            conn.execute(m.approval.update().where(m.approval.c.id == approval_id).values(contract="other"))
        elif fault == "company":
            target = "other"
        else:
            conn.execute(m.approval.update().where(m.approval.c.id == approval_id).values(card_json='{"changed":true}'))
        with pytest.raises((DBAPIError, ValueError)), conn.begin_nested():
            if fault == "card":
                commit_consent(conn, approval_id, target, route)
            else:
                conn.execute(text("SELECT erpclaw_hosted_consent_commit(:id, :company, :route)"),
                             {"id": approval_id, "company": target, "route": route})
        assert not conn.execute(select(m.hosted_books_consent)).first()


def test_definer_commits_verified_grant(engine):
    with engine.begin() as conn:
        company_id = conn.execute(select(m.company.c.id)).scalars().first()
        row = consent(company_id, conn=conn)
        commit_consent(conn, row["approval_id"], company_id, row["route_digest"])
        assert live_consent(conn, company_id, row) is not None


@pytest.mark.postgres_only("migration history")
def test_upgrade_refuses_orphan_consent_visibly(engine):
    from conftest import drop_everything
    from datetime import datetime, timezone
    from erpclaw_core import migrate

    drop_everything(engine)
    with engine.begin() as conn:
        migrate.upgrade(conn, "0018")
        conn.execute(m.company.insert().values(id="books", name="Books", functional_currency="USD",
                                              fiscal_year_start_month=1, created_at=datetime.now(timezone.utc)))
        conn.execute(m.hosted_books_consent.insert().values(
            company_id="books", profile_name="hosted", provider="provider", model_id="model",
            endpoint_host="models.example.invalid", route_digest="a" * 64, route_version="1",
            retention_version="1", wording_version="1", consented_at=datetime.now(timezone.utc),
            consented_by="owner", status="live", approval_id="missing", operation_key="grant"))
    with pytest.raises(RuntimeError, match="hosted_books_consent has 1 orphan"):
        with engine.begin() as conn:
            migrate.upgrade(conn)
    with engine.connect() as conn:
        assert len(conn.execute(select(m.hosted_books_consent)).all()) == 1
