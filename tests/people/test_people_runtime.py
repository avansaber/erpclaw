"""The add_person path under a genuine runtime login, and the database refusing plain-SQL writes."""
from __future__ import annotations

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from erpclaw_core import approvals, grants
from erpclaw_core import models as m
from erpclaw_core import principals as pr
from erpclaw_core.common import company_ctx
from erpclaw_core.db import make_engine
from erpclaw_core.plugins import REGISTRY


def owner_row(engine) -> dict:
    with engine.connect() as conn:
        return pr.owner(conn)


@pytest.mark.postgres_only("roles and grants")
def test_add_person_commits_as_runtime_login_and_session_still_validates(engine, runtime_login):
    rt = make_engine(runtime_login)
    try:
        assert grants.validate_runtime_session(rt) is None
        with rt.connect() as conn:
            me = conn.exec_driver_sql("SELECT session_user").scalar()
        # propose and approve as the owner principal, but over the runtime connection
        with rt.connect() as conn:
            own = pr.owner(conn)
        card = approvals.propose(rt, REGISTRY.contracts["add_person"],
                                 {"name": "RtPriya", "role": "bookkeeper"}, principal=own)
        assert card.status == "card"
        with rt.connect() as conn:
            own2 = pr.owner(conn)
        out = approvals.approve(rt, card.approval_id, card.digest, principal=own2)
        assert out.status == "committed"
        assert out.text == "Added RtPriya as a bookkeeper."
        assert grants.validate_runtime_session(rt) is None
        with engine.connect() as conn:
            cid = company_ctx(conn).company_id
            pid = conn.execute(select(m.principal.c.id).where(m.principal.c.name == "RtPriya")).scalar_one()
            have = sorted(conn.execute(select(m.principal_grant.c.permission).where(
                m.principal_grant.c.principal_id == pid, m.principal_grant.c.company_id == cid)).scalars())
            assert have == ["draft", "view"]
    finally:
        rt.dispose()


@pytest.mark.postgres_only("roles and grants")
def test_runtime_plain_sql_cannot_change_people_or_grant_admin(engine, runtime_login):
    rt = make_engine(runtime_login)
    try:
        with engine.connect() as conn:
            pid = conn.execute(select(m.principal.c.id).limit(1)).scalar_one()
            cid = conn.execute(select(m.company.c.id).limit(1)).scalar_one()
        # the person cards may set a person's disabled flag and grants version and delete grant rows (rolled back
        # here, so nothing changes); every other column of a person, and deleting a person, stay refused
        with rt.connect() as conn:
            with conn.begin() as tx:
                conn.exec_driver_sql("UPDATE principal SET disabled = disabled, grants_version = grants_version")
                conn.exec_driver_sql("DELETE FROM principal_grant WHERE permission = 'none'")
                tx.rollback()
        for statement in ("UPDATE principal SET id = id", "UPDATE principal SET name = name",
                          "UPDATE principal SET token_sha256 = NULL",
                          "UPDATE principal SET kind = kind", "UPDATE principal SET created_at = created_at",
                          "DELETE FROM principal"):
            with pytest.raises(DBAPIError, match="permission denied"):
                with rt.begin() as conn:
                    conn.exec_driver_sql(statement)
        with pytest.raises(DBAPIError, match="only grant view, draft, approve, post, reverse"):
            with rt.begin() as conn:
                conn.exec_driver_sql(
                    "INSERT INTO principal_grant (principal_id, company_id, permission) "
                    f"VALUES ('{pid}', '{cid}', 'administer_users')")
        with pytest.raises(DBAPIError, match="must be an enabled person"):
            with rt.begin() as conn:
                conn.exec_driver_sql(
                    "INSERT INTO principal (id, name, kind, disabled, grants_version, token_sha256, created_at) "
                    "VALUES ('00000000-0000-4000-8000-000000000099', 'BadToken', 'person', false, 1, "
                    "'abc', now())")
    finally:
        rt.dispose()
