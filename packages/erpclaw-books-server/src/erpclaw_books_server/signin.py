"""Sign-in with a one-time code, sessions, and the token against forged requests.

The logic module only: plain `def` functions the caller runs in a worker
thread. The server setup adds the routes and the cookies. Only hashes cross the
database: the code and the session secret never go into a row, a log, or an
error message.
"""
from __future__ import annotations

import secrets
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.engine import Engine

from erpclaw_core import credentials, dialect, models as m, principals
from erpclaw_core.common import new_id, now

IDLE_MINUTES = 30
ABSOLUTE_HOURS = 12


class SignInRefused(Exception):
    """Every sign-in failure, with one plain message."""


def sign_in(engine: Engine, name: str, code: str, user_agent: str | None) -> str:
    """Use one sign-in code and open a session; returns the session secret, shown once."""
    name = name.strip() if isinstance(name, str) else ""
    code = code.strip() if isinstance(code, str) else ""
    at = now()
    with engine.begin() as conn:
        row = conn.execute(select(m.principal).where(m.principal.c.name == name)).mappings().first()
        if row is None:
            raise SignInRefused("That name or code does not work.")
        person = dict(row)
        if person["disabled"]:
            raise SignInRefused("That name or code does not work.")
        if dialect.second_person(conn, person["name"]):
            # The second wall: a dormant second principal still cannot sign in.
            raise SignInRefused(dialect.SINGLE_PERSON_MESSAGE)
        digest = principals.code_digest(code)
        found = conn.execute(select(m.principal_sign_in).where(
            m.principal_sign_in.c.code_sha256 == digest)).mappings().first()
        if (found is None or found["principal_id"] != person["id"]
                or found["used_at"] is not None or found["expires_at"] <= at):
            raise SignInRefused("That name or code does not work.")
        used = conn.execute(update(m.principal_sign_in).where(
            m.principal_sign_in.c.code_sha256 == digest,
            m.principal_sign_in.c.used_at.is_(None)).values(used_at=at)).rowcount
        if used == 0:
            raise SignInRefused("That name or code does not work.")
        secret = credentials.fresh_token(lambda: secrets.token_urlsafe(32))
        conn.execute(m.principal_session.insert().values(
            id=new_id(), principal_id=person["id"],
            secret_sha256=principals.session_digest(secret),
            created_at=at, last_seen_at=at,
            idle_expires_at=at + timedelta(minutes=IDLE_MINUTES),
            expires_at=at + timedelta(hours=ABSOLUTE_HOURS),
            user_agent=credentials.screen(user_agent[:200]) if isinstance(user_agent, str) else None))
        return secret


def who(engine: Engine, secret: str | None) -> dict | None:
    """The signed-in principal's row, or null; an ended session stays ended."""
    if not secret or not isinstance(secret, str):
        return None
    at = now()
    with engine.begin() as conn:
        row = conn.execute(select(m.principal_session).where(
            m.principal_session.c.secret_sha256 == principals.session_digest(secret))).mappings().first()
        if row is None:
            return None
        session = dict(row)
        if session["ended_at"] is not None:
            return None
        if at >= session["expires_at"]:
            conn.execute(update(m.principal_session).where(
                m.principal_session.c.id == session["id"],
                m.principal_session.c.ended_at.is_(None)).values(ended_at=at, ended_why="expired"))
            return None
        if at >= session["idle_expires_at"]:
            conn.execute(update(m.principal_session).where(
                m.principal_session.c.id == session["id"],
                m.principal_session.c.ended_at.is_(None)).values(ended_at=at, ended_why="expired"))
            return None
        person = conn.execute(select(m.principal).where(
            m.principal.c.id == session["principal_id"])).mappings().first()
        if person is not None and dialect.second_person(conn, person["name"]):
            person = None  # a dormant second person's session ends like a disabled one's
        if person is None or person["disabled"]:
            conn.execute(update(m.principal_session).where(
                m.principal_session.c.id == session["id"],
                m.principal_session.c.ended_at.is_(None)).values(ended_at=at, ended_why="disabled"))
            return None
        conn.execute(update(m.principal_session).where(
            m.principal_session.c.id == session["id"]).values(
                last_seen_at=at, idle_expires_at=at + timedelta(minutes=IDLE_MINUTES)))
        return {"id": person["id"], "name": person["name"],
                "disabled": person["disabled"], "grants_version": person["grants_version"]}


def sign_out(engine: Engine, secret: str | None) -> None:
    """End one open session; a wrong secret ends nothing and raises nothing."""
    if not secret or not isinstance(secret, str):
        return None
    with engine.begin() as conn:
        row = conn.execute(select(m.principal_session.c.id, m.principal_session.c.ended_at).where(
            m.principal_session.c.secret_sha256 == principals.session_digest(secret))).mappings().first()
        if row is None or row["ended_at"] is not None:
            return None
        conn.execute(update(m.principal_session).where(
            m.principal_session.c.id == row["id"],
            m.principal_session.c.ended_at.is_(None)).values(ended_at=now(), ended_why="sign_out"))
    return None


def new_csrf() -> str:
    """A fresh token against forged requests, for the double-submit cookie."""
    return credentials.fresh_token(lambda: secrets.token_urlsafe(32))


def csrf_ok(cookie_value: str | None, sent_value: str | None) -> bool:
    """True when both tokens are non-empty 43-character strings and equal."""
    if (not isinstance(cookie_value, str) or not isinstance(sent_value, str)
            or not cookie_value or not sent_value
            or len(cookie_value) != 43 or len(sent_value) != 43):
        return False
    return secrets.compare_digest(cookie_value, sent_value)
