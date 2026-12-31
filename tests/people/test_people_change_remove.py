"""Changing a person's role and removing a person, by card through the door.

A removal disables the person and revokes every right, ends the sessions and the sign-in codes at once, and never
deletes a row. The owner keeps every right, and nobody changes or removes themselves.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import administration as admin
from erpclaw_core import approvals, grants
from erpclaw_core import models as m
from erpclaw_core import principals as pr
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.db import make_engine
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company

from backup.backup_support import open_target, pg_new  # noqa: F401 (a fixture)
from backup.backup_support import snapshot as rows_of
from bookdiff import snapshot

# The door is imported inside the tests, not here: the CLI tests fake erpclaw_core.door through sys.modules, which
# only works while the real module was never imported.

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}
GONE = ("That card was made before a change to who may do what, so it can no longer be approved. "
        "Ask again for a fresh one.")


def person(engine, name: str = "owner") -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(m.principal).where(m.principal.c.name == name)).mappings().one())


def give_owner_role(engine, name: str) -> None:
    """A second person with every right: no card gives it, so the test writes it as the books' own login."""
    with engine.begin() as conn:
        admin.add_principal(conn, name, admin.ROLES["owner"], [company_ctx(conn).company_id])


def card(engine, action: str, fields: dict, who: str = "owner") -> dict:
    from erpclaw_core import door

    out = door.act(engine, action, fields, person(engine, who))
    assert out["kind"] == "card", out
    return out


def approve(engine, made: dict, who: str = "owner") -> dict:
    from erpclaw_core import door

    return door.approve(engine, made["card_id"], made["digest"], person(engine, who))


def done(engine, action: str, fields: dict, who: str = "owner", approver: str = "owner") -> dict:
    out = approve(engine, card(engine, action, fields, who), approver)
    assert out["kind"] == "posted", out
    return out


def refused(engine, action: str, fields: dict, who: str = "owner") -> dict:
    from erpclaw_core import door

    out = door.act(engine, action, fields, person(engine, who))
    assert out["kind"] == "refusal", out
    return out


def rights(engine, name: str, company_id: str | None = None) -> set[str]:
    g = m.principal_grant
    with engine.connect() as conn:
        q = select(g.c.permission).where(g.c.principal_id == person(engine, name)["id"])
        if company_id is not None:
            q = q.where(g.c.company_id == company_id)
        return set(conn.execute(q).scalars())


def audit_rows(engine, action: str) -> list[dict]:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.audit_log).where(m.audit_log.c.action == action)
                                              .order_by(m.audit_log.c.at)).mappings()]


def first_company(engine) -> str:
    with engine.connect() as conn:
        return company_ctx(conn).company_id


@pytest.mark.postgres_only("roles and grants")
def test_change_role_rewrites_grants_and_invalidates_the_card(engine):
    """Test 4. Priya, a manager, prepares an invoice card; the owner changes her to viewer. Her rights on this
    company become the viewer's, her version moves once, her waiting card can no longer be approved, and her rights
    in a second company stay as they were. The door works on books with one company, so with the second company in
    the books the change card is proposed for this company by approvals.propose and approved through the door."""
    from erpclaw_core import door

    first = first_company(engine)
    done(engine, "add_person", {"name": "Priya", "role": "manager"})
    assert rights(engine, "Priya", first) == set(admin.ROLES["manager"])
    invoice = card(engine, "create_invoice", dict(INVOICE), "Priya")

    second = create_company(engine, "Other Books", "USD", 1)
    with engine.begin() as conn:  # her rights there, as the owner's own command would leave them
        for permission in admin.ROLES["manager"]:
            conn.execute(m.principal_grant.insert().values(principal_id=person(engine, "Priya")["id"],
                                                           company_id=second, permission=permission))
    version = person(engine, "Priya")["grants_version"]

    made = approvals.propose(engine, REGISTRY.contracts["change_person"], {"name": "Priya", "role": "viewer"},
                             principal=person(engine), company_id=first)
    assert made.status == "card", made.text
    assert ["Name", "Priya"] in made.card["lines"]
    assert ["Role now", "Manager"] in made.card["lines"]
    assert ["New role", "Read only"] in made.card["lines"]
    posted = door.approve(engine, made.approval_id, made.digest, person(engine))
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Changed Priya to viewer."
    assert posted["ledger"] == []

    assert rights(engine, "Priya", first) == set(admin.ROLES["viewer"])
    assert rights(engine, "Priya", second) == set(admin.ROLES["manager"])
    priya = person(engine, "Priya")
    assert priya["grants_version"] == version + 1
    assert priya["disabled"] is False

    [row] = audit_rows(engine, "change_person")
    assert (row["document_type"], row["document_id"], row["actor"]) == ("principal", priya["id"], "owner")
    assert len(audit_rows(engine, "commit:change_person")) == 1

    out = approve(engine, invoice)
    assert (out["kind"], out["code"], out["text"]) == ("refusal", "invalidated", GONE)


@pytest.mark.postgres_only("roles and grants")
def test_remove_person_ends_sessions_codes_and_cards(engine, tmp_path, pg_new):  # noqa: F811
    """Test 5, and the backup round trip with a removed person. Priya has an open session, a live sign-in code, a
    bearer token and a waiting card. After her removal she is disabled with no rights, her session ended, her code
    used, her card still listed until it is touched and then answered with the invalidated words; sign-in, the
    users command and her token are refused. Her rows stay, and a backup restores them as they are."""
    from erpclaw_books_server import signin
    from erpclaw_core import backup as bk
    from erpclaw_core import door

    done(engine, "add_person", {"name": "Priya", "role": "bookkeeper"})
    with engine.begin() as conn:
        bearer = admin.issue_token(conn, "Priya")
        opened = admin.mint_sign_in_code(conn, "Priya", actor="owner")
    session = signin.sign_in(engine, "Priya", opened, "a browser")
    assert signin.who(engine, session)["name"] == "Priya"
    with engine.begin() as conn:
        live = admin.mint_sign_in_code(conn, "Priya", actor="owner")
    waiting = card(engine, "create_invoice", dict(INVOICE), "Priya")
    version = person(engine, "Priya")["grants_version"]

    made = card(engine, "remove_person", {"name": "Priya"})
    assert made["prepared_by"] == "owner"
    posted = approve(engine, made)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Removed Priya."

    priya = person(engine, "Priya")
    assert priya["disabled"] is True
    assert priya["grants_version"] == version + 1
    assert rights(engine, "Priya") == set()
    with engine.connect() as conn:
        sessions = conn.execute(select(m.principal_session).where(
            m.principal_session.c.principal_id == priya["id"])).mappings().all()
        codes = conn.execute(select(m.principal_sign_in).where(
            m.principal_sign_in.c.principal_id == priya["id"])).mappings().all()
    assert [(s["ended_at"] is not None, s["ended_why"]) for s in sessions] == [(True, "disabled")]
    assert len(codes) == 2 and all(c["used_at"] is not None for c in codes)
    [row] = audit_rows(engine, "remove_person")
    assert (row["document_type"], row["document_id"], row["actor"]) == ("principal", priya["id"], "owner")
    assert '"removed": true' in row["detail"]
    assert [r["detail"] for r in audit_rows(engine, "end_sessions")] == \
        ['{"count": 1, "principal": "Priya", "why": "disabled"}']
    assert [r["detail"] for r in audit_rows(engine, "cancel_sign_in_codes")] == \
        ['{"count": 1, "principal": "Priya"}']
    assert len(audit_rows(engine, "commit:remove_person")) == 1

    # her card waits on the owner's list until it is touched; approving it answers the invalidated words
    assert waiting["card_id"] in [c["card_id"] for c in door.waiting(engine, person(engine))]
    out = approve(engine, waiting)
    assert (out["kind"], out["code"], out["text"]) == ("refusal", "invalidated", GONE)
    assert waiting["card_id"] not in [c["card_id"] for c in door.waiting(engine, person(engine))]

    # every way back in is shut
    assert signin.who(engine, session) is None
    with pytest.raises(signin.SignInRefused):
        signin.sign_in(engine, "Priya", live, "a browser")
    with pytest.raises(Refusal) as users_command:
        door.person(engine, "Priya")
    assert users_command.value.code == "forbidden"
    with engine.connect() as conn, pytest.raises(Refusal) as bearer_call:
        pr.authenticate(conn, bearer)
    assert bearer_call.value.code == "unauthenticated"

    # a backup round trip keeps her as she is: disabled, with no rights, every row of hers still there
    bk.backup(engine, tmp_path / "b")
    target = pg_new()
    bk.restore(tmp_path / "b", target)
    restored = open_target(target)
    try:
        kept, here = rows_of(restored), rows_of(engine)
        for table in ("principal", "principal_grant", "principal_session", "principal_sign_in", "audit_log"):
            assert kept[table] == here[table], table
        assert [p["disabled"] for p in kept["principal"] if p["name"] == "Priya"] == [True]
    finally:
        restored.dispose()


@pytest.mark.postgres_only("roles and grants")
def test_owner_and_self_refusals(engine):
    """Test 6. The owner (the person named owner) cannot be removed or demoted; nobody changes or removes
    themselves; an unknown name, a removed person and the same role are refused; each refusal changes nothing.
    Another person with the owner role may be demoted and removed. The refusals hold at approval as well: the
    approver may not be the person, and a person removed meanwhile is refused."""
    first = first_company(engine)
    done(engine, "add_person", {"name": "Priya", "role": "manager"})
    give_owner_role(engine, "Co")
    before = snapshot(engine)

    for action, fields, who, code, words in (
            ("remove_person", {"name": "owner"}, "owner", "owner_change", "The owner cannot be removed."),
            ("change_person", {"name": "owner", "role": "manager"}, "owner", "owner_change",
             "The owner keeps every right."),
            ("change_person", {"name": "owner", "role": "viewer"}, "Co", "owner_change",
             "The owner keeps every right."),
            ("change_person", {"name": "Co", "role": "manager"}, "Co", "self_change",
             "You cannot change your own role."),
            ("remove_person", {"name": "Co"}, "Co", "self_change", "You cannot remove yourself."),
            ("change_person", {"name": "Priya", "role": "viewer"}, "Priya", "self_change",
             "You cannot change your own role."),
            ("remove_person", {"name": "Nobody"}, "owner", "no_principal", "There is no person called Nobody."),
            ("change_person", {"name": "Nobody", "role": "viewer"}, "owner", "no_principal",
             "There is no person called Nobody."),
            ("change_person", {"name": "Priya", "role": "manager"}, "owner", "role_unchanged",
             "Priya is already a manager."),
            ("change_person", {"name": "Priya", "role": "owner"}, "owner", "invalid_field",
             "The owner role cannot be given by card. The role is viewer, bookkeeper or manager.")):
        out = refused(engine, action, fields, who)
        assert (out["code"], out["text"]) == (code, words), (action, fields, who, out)
    assert snapshot(engine) == before

    # at approval: the approver is the person named on the card
    made = card(engine, "change_person", {"name": "Co", "role": "manager"})
    out = approve(engine, made, "Co")
    assert (out["kind"], out["code"]) == ("refusal", "self_change"), out
    assert "You cannot change your own role." in out["text"]
    made = card(engine, "remove_person", {"name": "Co"})
    out = approve(engine, made, "Co")
    assert (out["kind"], out["code"]) == ("refusal", "self_change"), out
    assert rights(engine, "Co", first) == set(admin.ROLES["owner"])
    assert person(engine, "Co")["disabled"] is False

    # another person with the owner role may be demoted, then removed
    assert done(engine, "change_person", {"name": "Co", "role": "manager"})["text"] == "Changed Co to manager."
    assert rights(engine, "Co", first) == set(admin.ROLES["manager"])
    assert done(engine, "remove_person", {"name": "Co"})["text"] == "Removed Co."
    for action, fields, words in (
            ("change_person", {"name": "Co", "role": "viewer"}, "Co has been removed, so their role cannot change."),
            ("remove_person", {"name": "co"}, "Co is already removed.")):
        out = refused(engine, action, fields)
        assert (out["code"], out["text"]) == ("person_removed", words), out

    # a person removed between the card and its approval
    one, two = card(engine, "remove_person", {"name": "Priya"}), card(engine, "remove_person", {"name": "Priya"})
    assert approve(engine, one)["kind"] == "posted"
    out = approve(engine, two)
    assert (out["kind"], out["code"]) == ("refusal", "person_removed"), out
    assert len(audit_rows(engine, "remove_person")) == 2


@pytest.mark.postgres_only("roles and grants")
def test_a_removed_name_stays_taken(engine):
    """Test 7. After her removal, adding a person with her name is refused, in any letter case."""
    done(engine, "add_person", {"name": "Priya", "role": "viewer"})
    done(engine, "remove_person", {"name": "Priya"})
    for name in ("Priya", "PRIYA"):
        out = refused(engine, "add_person", {"name": name, "role": "viewer"})
        assert out["code"] == "principal_exists", out
    with engine.connect() as conn:
        assert len(conn.execute(select(m.principal.c.id).where(m.principal.c.name == "Priya")).all()) == 1


@pytest.mark.postgres_only("roles and grants")
def test_cards_commit_as_the_runtime_role(engine, runtime_login):
    """Test 8. Under a genuine runtime login, one role change and one removal commit (with a session and a code to
    end), and the owner role is refused by card with its words."""
    from erpclaw_books_server import signin

    rt = make_engine(runtime_login)
    try:
        def run(action: str, fields: dict):
            with rt.connect() as conn:
                own = pr.owner(conn)
            made = approvals.propose(rt, REGISTRY.contracts[action], fields, principal=own)
            assert made.status == "card", made.text
            with rt.connect() as conn:
                own = pr.owner(conn)
            return approvals.approve(rt, made.approval_id, made.digest, principal=own)

        assert run("add_person", {"name": "RtPriya", "role": "bookkeeper"}).status == "committed"
        out = run("change_person", {"name": "RtPriya", "role": "manager"})
        assert (out.status, out.text) == ("committed", "Changed RtPriya to manager."), out.text
        assert rights(engine, "RtPriya", first_company(engine)) == set(admin.ROLES["manager"])
        out = run("change_person", {"name": "RtPriya", "role": "viewer"})
        assert (out.status, out.text) == ("committed", "Changed RtPriya to viewer."), out.text
        assert rights(engine, "RtPriya") == {"view"}

        with engine.begin() as conn:
            code = admin.mint_sign_in_code(conn, "RtPriya", actor="owner")
        signin.sign_in(engine, "RtPriya", code, None)
        with engine.begin() as conn:
            admin.mint_sign_in_code(conn, "RtPriya", actor="owner")
        out = run("remove_person", {"name": "RtPriya"})
        assert (out.status, out.text) == ("committed", "Removed RtPriya."), out.text
        gone = person(engine, "RtPriya")
        assert gone["disabled"] is True and gone["grants_version"] == 4
        assert rights(engine, "RtPriya") == set()
        with engine.connect() as conn:
            assert conn.execute(select(m.principal_session.c.ended_why).where(
                m.principal_session.c.principal_id == gone["id"])).scalars().all() == ["disabled"]
            assert all(conn.execute(select(m.principal_sign_in.c.used_at).where(
                m.principal_sign_in.c.principal_id == gone["id"])).scalars())

        with rt.connect() as conn:
            own = pr.owner(conn)
        with pytest.raises(Refusal) as owner_role:
            approvals.propose(rt, REGISTRY.contracts["change_person"], {"name": "RtPriya", "role": "owner"},
                              principal=own)
        assert (owner_role.value.code, owner_role.value.message) == (
            "invalid_field", "The owner role cannot be given by card. The role is viewer, bookkeeper or manager.")
        assert grants.validate_runtime_session(rt) is None
    finally:
        rt.dispose()
