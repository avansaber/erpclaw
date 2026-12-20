"""Sign in with a code, stay signed in, sign out (the logic module)."""
from __future__ import annotations

import re
import secrets
from datetime import timedelta

import pytest
from sqlalchemy import select, text, update

from erpclaw_books_server import signin
from erpclaw_core import administration, models as m
from erpclaw_core.common import new_id, now
from erpclaw_core.principals import code_digest, session_digest

from bookdiff import changes, snapshot

MESSAGE = "That name or code does not work."


@pytest.fixture
def ana(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Ana", ["view", "draft", "approve", "post"], [cid])
        return dict(conn.execute(select(m.principal).where(
            m.principal.c.name == "Ana")).mappings().one())


def _mint(engine, name="Ana"):
    with engine.begin() as conn:
        return administration.mint_sign_in_code(conn, name, "owner")


def _session(engine, secret):
    with engine.connect() as conn:
        return dict(conn.execute(select(m.principal_session).where(
            m.principal_session.c.secret_sha256 == session_digest(secret))).mappings().one())


@pytest.mark.postgres_only("roles and grants")
def test_sign_in_opens_a_session_and_uses_the_code_once(engine, ana):
    assert (signin.IDLE_MINUTES, signin.ABSOLUTE_HOURS) == (30, 12)
    code = _mint(engine)
    before = snapshot(engine)
    secret = signin.sign_in(engine, "Ana", code, "test browser")
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", secret)
    with engine.connect() as conn:
        used = conn.execute(select(m.principal_sign_in.c.used_at).where(
            m.principal_sign_in.c.code_sha256 == code_digest(code))).scalar_one()
        assert used is not None
        session = conn.execute(select(m.principal_session).where(
            m.principal_session.c.secret_sha256 == session_digest(secret))).mappings().one()
        assert session["principal_id"] == ana["id"]
        assert session["idle_expires_at"] - session["last_seen_at"] == timedelta(minutes=30)
        assert session["expires_at"] - session["created_at"] == timedelta(hours=12)
        assert session["ended_at"] is None and session["ended_why"] is None
        assert session["user_agent"] == "test browser"
        assert secret != session["id"] and secret != session["secret_sha256"]
        assert not conn.execute(text(
            "SELECT 1 FROM principal_session s WHERE row_to_json(s)::text LIKE :value"),
            {"value": "%" + secret + "%"}).first()
        assert not conn.execute(text(
            "SELECT 1 FROM principal_sign_in s WHERE row_to_json(s)::text LIKE :value"),
            {"value": "%" + code + "%"}).first()
    got = changes(before, snapshot(engine))
    assert set(got) == {"principal_sign_in", "principal_session"}
    assert len(got["principal_session"]["added"]) == 1
    assert got["principal_session"]["removed"] == [] and got["principal_session"]["changed"] == []
    assert len(got["principal_sign_in"]["changed"]) == 1
    assert got["principal_sign_in"]["added"] == [] and got["principal_sign_in"]["removed"] == []


@pytest.mark.postgres_only("roles and grants")
def test_sign_in_strips_spaces_and_keeps_200_characters_of_user_agent(engine, ana):
    code = _mint(engine)
    secret = signin.sign_in(engine, "  Ana  ", "  " + code + "  ", "a" * 300)
    assert signin.who(engine, secret)["name"] == "Ana"
    assert _session(engine, secret)["user_agent"] == "a" * 200


@pytest.mark.postgres_only("roles and grants")
def test_sign_in_failures_share_one_message_and_change_nothing(engine, ana):
    spent = _mint(engine)
    signin.sign_in(engine, "Ana", spent, "ua")
    other = _mint(engine)
    owners = _mint(engine, "owner")
    expired_code = "EXPIRED-" + secrets.token_hex(8)
    with engine.begin() as conn:
        # A code's columns freeze at insert (only used_at may change), so the
        # expired row is inserted already expired, as the admin tests do.
        at = now() - timedelta(hours=1)
        conn.execute(m.principal_sign_in.insert().values(
            code_sha256=code_digest(expired_code), principal_id=ana["id"], created_at=at,
            expires_at=at + timedelta(minutes=10), used_at=None, created_by="owner", run_id=None))
    before = snapshot(engine)
    for name, code in [("Ana", spent), ("Nobody", other), ("Ana", "not a real code"),
                       ("Ana", owners), ("Ana", expired_code), ("", other), ("Ana", ""),
                       ("   ", "   "), ("ana", other)]:
        with pytest.raises(signin.SignInRefused) as failed:
            signin.sign_in(engine, name, code, "ua")
        assert str(failed.value) == MESSAGE
    assert changes(before, snapshot(engine)) == {}


@pytest.mark.postgres_only("roles and grants")
def test_who_returns_the_person_and_refreshes_the_session(engine, ana):
    secret = signin.sign_in(engine, "Ana", _mint(engine), "ua")
    with engine.begin() as conn:
        old = conn.execute(select(m.principal_session.c.last_seen_at).where(
            m.principal_session.c.secret_sha256 == session_digest(secret))).scalar_one()
        back = old - timedelta(minutes=5)
        conn.execute(update(m.principal_session).where(
            m.principal_session.c.secret_sha256 == session_digest(secret)).values(last_seen_at=back))
    assert signin.who(engine, secret) == {"id": ana["id"], "name": "Ana",
                                          "disabled": ana["disabled"],
                                          "grants_version": ana["grants_version"]}
    row = _session(engine, secret)
    assert row["last_seen_at"] > back
    assert row["idle_expires_at"] - row["last_seen_at"] == timedelta(minutes=30)
    assert row["ended_at"] is None and row["ended_why"] is None


@pytest.mark.postgres_only("roles and grants")
def test_who_with_an_unknown_secret_returns_null(engine, ana):
    secret = signin.sign_in(engine, "Ana", _mint(engine), "ua")
    assert signin.who(engine, secret)["name"] == "Ana"
    assert signin.who(engine, secrets.token_urlsafe(32)) is None
    assert signin.who(engine, "") is None
    assert signin.who(engine, None) is None


@pytest.mark.postgres_only("roles and grants")
def test_sign_out_ends_the_session_and_a_wrong_secret_raises_nothing(engine, ana):
    secret = signin.sign_in(engine, "Ana", _mint(engine), "ua")
    assert signin.sign_out(engine, secret) is None
    row = _session(engine, secret)
    assert row["ended_why"] == "sign_out" and row["ended_at"] is not None
    assert signin.who(engine, secret) is None
    assert signin.sign_out(engine, secrets.token_urlsafe(32)) is None
    assert signin.sign_out(engine, secret) is None
    assert signin.sign_out(engine, None) is None


@pytest.mark.postgres_only("roles and grants")
def test_who_ends_an_idle_session_as_expired(engine, ana):
    secret = signin.sign_in(engine, "Ana", _mint(engine), "ua")
    with engine.begin() as conn:
        conn.execute(update(m.principal_session).where(
            m.principal_session.c.secret_sha256 == session_digest(secret)).values(
                idle_expires_at=now() - timedelta(minutes=1)))
    assert signin.who(engine, secret) is None
    row = _session(engine, secret)
    assert row["ended_why"] == "expired" and row["ended_at"] is not None


@pytest.mark.postgres_only("roles and grants")
def test_who_ends_a_past_absolute_expiry_as_expired(engine, ana):
    # expires_at freezes at insert, so the lapsed session is inserted already lapsed.
    secret = secrets.token_urlsafe(32)
    with engine.begin() as conn:
        at = now() - timedelta(hours=13)
        conn.execute(m.principal_session.insert().values(
            id=new_id(), principal_id=ana["id"], secret_sha256=session_digest(secret),
            created_at=at, last_seen_at=at + timedelta(hours=1),
            idle_expires_at=at + timedelta(hours=1, minutes=30),
            expires_at=at + timedelta(hours=12), ended_at=None, ended_why=None, user_agent="ua"))
    assert signin.who(engine, secret) is None
    row = _session(engine, secret)
    assert row["ended_why"] == "expired" and row["ended_at"] is not None


@pytest.mark.postgres_only("roles and grants")
def test_who_ends_the_session_of_a_disabled_person(engine, ana):
    secret = signin.sign_in(engine, "Ana", _mint(engine), "ua")
    with engine.begin() as conn:
        conn.execute(update(m.principal).where(
            m.principal.c.id == ana["id"]).values(disabled=True))
    assert signin.who(engine, secret) is None
    row = _session(engine, secret)
    assert row["ended_why"] == "disabled" and row["ended_at"] is not None


def test_csrf_tokens():
    token = signin.new_csrf()
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
    assert signin.new_csrf() != token
    assert signin.csrf_ok(token, token) is True
    assert signin.csrf_ok(token, signin.new_csrf()) is False
    assert signin.csrf_ok(token, "") is False
    assert signin.csrf_ok("", token) is False
    assert signin.csrf_ok("0123456789", "0123456789") is False
    assert signin.csrf_ok(token, None) is False
    assert signin.csrf_ok(None, token) is False
