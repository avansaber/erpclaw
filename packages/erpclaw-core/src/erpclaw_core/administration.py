"""Principals and grants, and the company's settings: mostly the owner only.

`add_person` runs from an approved card: the runtime role may insert a
principal row and its grant rows, and lock a principal's row, but holds no
UPDATE and no DELETE on either. All other functions here run under the
owner's credential (`init`, `erpclaw users`), never from the long-running
process, so under the runtime credential each of those fails with permission
denied. A grant change takes only the principal's row FOR UPDATE and bumps
its grants_version; cards are invalidated lazily by their grants version, so
no card row is taken here.
"""
from __future__ import annotations

import base64
import json
import secrets
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.engine import Connection, Engine

from . import credentials, dialect, models as m
from .common import Ctx, Refusal, audit, company_ctx, new_id, now
from .contracts import Input, Preview, Result, Shown, WriteContract, state_token
from .principals import OWNER, code_digest, token_digest

from typing import Literal

from pydantic import Field, field_validator

OWNER_ONLY = True  # the runtime-policy scanner skips this module (tests/test_runtime_role.py)

ROLES: dict[str, tuple[str, ...]] = {
    "viewer": ("view",),
    "bookkeeper": ("view", "draft"),
    "manager": ("view", "draft", "approve", "post", "reverse", "close_period", "export"),
    "owner": tuple(m.PERMISSIONS),  # all 10 rights, in PERMISSIONS order
}
ROLE_DISPLAY = {"owner": "Owner", "viewer": "Read only", "bookkeeper": "Bookkeeper", "manager": "Manager"}


def _locked(conn, name: str) -> dict:
    q = select(m.principal).where(m.principal.c.name == name)
    row = conn.execute(dialect.for_update(conn, q)).mappings().first()
    if row is None:
        raise Refusal(f"There is no principal called {credentials.screen(name, 'field 1')}.", "no_principal")
    return dict(row)


def _check(permissions) -> list[str]:
    bad = sorted(set(permissions) - set(m.PERMISSIONS))
    if bad:
        raise Refusal(
            f"Unknown permission {credentials.screen(bad[0], 'field 1')}; "
            f"the permissions are {', '.join(m.PERMISSIONS)}.", "bad_permission")
    return sorted(set(permissions))


def ensure_owner(conn, company_id: str) -> str:
    """The owner principal (made with the first company), with every permission on this company."""
    row = conn.execute(select(m.principal.c.id).where(m.principal.c.name == OWNER)).first()
    pid = row.id if row else new_id()
    if row is None:
        conn.execute(m.principal.insert().values(id=pid, name=OWNER, kind="person", disabled=False, grants_version=1,
                                                 token_sha256=None, created_at=now()))
    have = set(conn.execute(select(m.principal_grant.c.permission).where(
        m.principal_grant.c.principal_id == pid, m.principal_grant.c.company_id == company_id)).scalars())
    for perm in m.PERMISSIONS:
        if perm not in have:
            conn.execute(m.principal_grant.insert().values(principal_id=pid, company_id=company_id, permission=perm))
    return pid


def issue_token(conn, name: str) -> str:
    """A new API token for the principal, returned once; only its SHA-256 is kept (the old one stops working)."""
    dialect.refuse_if_second_person(conn, name)  # the one-person rule on SQLite
    p = _locked(conn, name)
    token = credentials.fresh_token(lambda: secrets.token_urlsafe(32))
    conn.execute(update(m.principal).where(m.principal.c.id == p["id"]).values(token_sha256=token_digest(token)))
    return token


def add_principal(conn, name: str, permissions, company_ids: list[str]) -> str:
    """A new principal with the permissions on each company; returns its API token, shown once."""
    credentials.refuse(name)
    dialect.refuse_if_second_person(conn, name)  # the one-person rule on SQLite
    if conn.execute(select(m.principal.c.id).where(m.principal.c.name == name)).first():
        raise Refusal(f"A principal called {name} already exists.", "principal_exists")
    perms = _check(permissions)
    pid = new_id()
    conn.execute(m.principal.insert().values(id=pid, name=name, kind="person", disabled=False, grants_version=1,
                                             token_sha256=None, created_at=now()))
    for cid in company_ids:
        for perm in perms:
            conn.execute(m.principal_grant.insert().values(principal_id=pid, company_id=cid, permission=perm))
    return issue_token(conn, name)


def grant(conn, name: str, permissions, company_id: str) -> int:
    p = _locked(conn, name)
    g = m.principal_grant
    have = set(conn.execute(select(g.c.permission).where(g.c.principal_id == p["id"],
                                                         g.c.company_id == company_id)).scalars())
    for perm in _check(permissions):
        if perm not in have:
            conn.execute(g.insert().values(principal_id=p["id"], company_id=company_id, permission=perm))
    return _bump(conn, p)


def revoke(conn, name: str, permissions, company_id: str) -> int:
    p = _locked(conn, name)
    g = m.principal_grant
    conn.execute(g.delete().where(g.c.principal_id == p["id"], g.c.company_id == company_id,
                                  g.c.permission.in_(_check(permissions))))
    return _bump(conn, p)


def disable(conn, name: str) -> int:
    p = _locked(conn, name)
    conn.execute(update(m.principal).where(m.principal.c.id == p["id"]).values(disabled=True))
    end_sessions(conn, p["id"], "disabled", OWNER)
    _cancel_codes(conn, p, OWNER, unexpired_only=False)
    return _bump(conn, p)


def _principal_audit(conn, p: dict, actor: str, action: str, **detail) -> None:
    """Principals belong to the books; attach their audit to an existing company."""
    cid = conn.execute(select(m.company.c.id).order_by(m.company.c.id).limit(1)).scalar()
    ctx = company_ctx(conn, actor=actor, company_id=cid)
    audit(ctx, action, "principal", p["id"], detail={"principal": credentials.screen(p["name"]), **detail})


def mint_sign_in_code(conn, name: str, actor: str, run_id: str | None = None) -> str:
    """Return a single-use, ten-minute code once; store only its hash in this transaction."""
    dialect.refuse_if_second_person(conn, name)  # the one-person rule on SQLite
    p = _locked(conn, name)
    if p["disabled"]:
        raise Refusal(
            f"The principal {credentials.screen(name, 'field 1')} is disabled; "
            "a sign-in code cannot be made.", "forbidden")
    code = credentials.fresh_token(
        lambda: base64.b32encode(secrets.token_bytes(16)).decode("ascii").rstrip("="))
    at = now()
    conn.execute(m.principal_sign_in.insert().values(
        code_sha256=code_digest(code), principal_id=p["id"], created_at=at,
        expires_at=at + timedelta(minutes=10), used_at=None, created_by=actor, run_id=run_id))
    _principal_audit(conn, p, actor, "mint_sign_in_code")
    return code


def _cancel_codes(conn, p: dict, actor: str, *, unexpired_only: bool) -> int:
    at = now()
    t = m.principal_sign_in
    q = update(t).where(t.c.principal_id == p["id"], t.c.used_at.is_(None))
    if unexpired_only:
        q = q.where(t.c.expires_at > at)
    count = conn.execute(q.values(used_at=at)).rowcount
    if count:
        _principal_audit(conn, p, actor, "cancel_sign_in_codes", count=count)
    return count


def cancel_sign_in_codes(conn, name: str, actor: str) -> int:
    """Use every still-valid code of this principal, preserving used and expired history."""
    return _cancel_codes(conn, _locked(conn, name), actor, unexpired_only=True)


def end_sessions(conn, principal_id: str, why: str, actor: str) -> int:
    """End this principal's open sessions and audit the reason in the caller's transaction."""
    if why not in ("sign_out", "expired", "disabled", "restored", "engine_start", "sign_out_all"):
        raise Refusal("That is not an allowed reason to end a session.", "bad_session_end_reason")
    p = conn.execute(dialect.for_update(
        conn, select(m.principal).where(m.principal.c.id == principal_id))).mappings().first()
    if p is None:
        raise Refusal("That principal does not exist.", "no_principal")
    t = m.principal_session
    count = conn.execute(update(t).where(t.c.principal_id == principal_id, t.c.ended_at.is_(None))
                         .values(ended_at=now(), ended_why=why)).rowcount
    if count:
        _principal_audit(conn, p, actor, "end_sessions", count=count, why=why)
    return count


def end_all_sessions_at_start(engine: Engine) -> None:
    """End open sessions and void valid unused codes atomically, without an audit or business write.

    One cutoff preserves credentials created after this call began. Voiding a code
    uses the existing consumption marker, used_at; ended and used history stays intact.
    """
    at = now()
    with engine.begin() as conn:
        s = m.principal_session
        conn.execute(update(s).where(s.c.ended_at.is_(None), s.c.created_at <= at)
                     .values(ended_at=at, ended_why="engine_start"))
        c = m.principal_sign_in
        conn.execute(update(c).where(c.c.used_at.is_(None), c.c.expires_at > at, c.c.created_at <= at)
                     .values(used_at=at))


def sign_out_principal(conn, name: str, actor: str) -> int:
    """Sign out every open session of the named principal."""
    return end_sessions(conn, _locked(conn, name)["id"], "sign_out_all", actor)


def list_sessions(conn, name: str | None = None) -> list[dict]:
    """Open sessions' owner-visible details, with no authentication hashes or secrets."""
    t = m.principal_session
    q = select(m.principal.c.name.label("principal"), t.c.id, t.c.created_at,
               t.c.last_seen_at, t.c.user_agent).join(m.principal, t.c.principal_id == m.principal.c.id)
    q = q.where(t.c.ended_at.is_(None))
    if name is not None:
        q = q.where(m.principal.c.name == name)
    rows = conn.execute(q.order_by(m.principal.c.name, t.c.created_at, t.c.id)).mappings()
    return credentials.screen([dict(row) for row in rows])


def _bump(conn, p: dict) -> int:
    """Every pending card this principal drafted becomes invalid (lazily, when next touched)."""
    version = p["grants_version"] + 1
    conn.execute(update(m.principal).where(m.principal.c.id == p["id"]).values(grants_version=version))
    return version


def set_date_order(conn, company_id: str, date_order: str, actor: str = OWNER) -> str | None:
    """How the owner writes figure dates ("MDY" or "DMY"), set or changed, with an audit row naming the old and new
    setting. It changes how dates in future requests are read, never a stored date. Returns the old setting."""
    if date_order not in m.DATE_ORDERS:
        raise Refusal(
            f"The date order is MDY (month first) or DMY (day first), "
            f"not {credentials.screen(date_order, 'field 1')}.", "bad_date_order")
    ctx = company_ctx(conn, actor=actor, company_id=company_id)
    q = select(m.company.c.date_order).where(m.company.c.id == ctx.company_id)
    old = conn.execute(dialect.for_update(conn, q)).scalar_one()
    if old != date_order:
        conn.execute(update(m.company).where(m.company.c.id == ctx.company_id).values(date_order=date_order))
        audit(ctx, "set_date_order", "company", ctx.company_id, detail={"from": old, "to": date_order})
    return old


def _have_name(conn: Connection, name: str) -> bool:
    """A name a person already has, compared in Python without letter case: SQL never folds case."""
    want = name.strip().lower()
    return any(have.lower() == want for have in conn.execute(select(m.principal.c.name)).scalars())


def add_person(conn: Connection, name: str, role: str, company_id: str) -> str:
    """Insert one person and its rights on this company only; returns the new person's id.

    Only inserts: one `principal` row (`kind` "person", not disabled, `grants_version` 1, no token)
    and one `principal_grant` row for each right of the role. A name a person already has,
    compared without letter case, is refused with `principal_exists`."""
    name = name.strip()
    credentials.refuse(name)
    if not name:
        raise Refusal("A name of 1 to 100 characters is needed.", "invalid_field", field="name")
    dialect.refuse_if_second_person(conn, name)  # the one-person rule on SQLite
    if role not in ROLES:
        raise Refusal(
            f"The role is viewer, bookkeeper, manager or owner, "
            f"not {credentials.screen(role, 'field 1')}.", "invalid_field", field="role")
    if _have_name(conn, name):
        raise Refusal(f"A person called {name} already exists.", "principal_exists")
    pid = new_id()
    conn.execute(m.principal.insert().values(id=pid, name=name, kind="person", disabled=False,
                                             grants_version=1, token_sha256=None, created_at=now()))
    for permission in ROLES[role]:
        conn.execute(m.principal_grant.insert().values(principal_id=pid, company_id=company_id,
                                                       permission=permission))
    return pid


_ROLE_MAY: dict[str, tuple[str, str]] = {
    "viewer": ("Look things up", "Prepare or approve cards, undo, add people, change settings"),
    "bookkeeper": ("Prepare cards, and look things up", "Approve, undo, add people, change settings"),
    "manager": ("Prepare and approve cards, undo, close periods, export, and look things up",
                "Add people, change settings"),
    "owner": ("Everything: prepare and approve cards, undo, add people, change settings",
              "Nothing is blocked"),
}



def _person_exists(ctx: Ctx, name: str) -> bool:
    return _have_name(ctx.conn, name)


ROLE_SENTENCE = {
    "viewer": "A viewer may look things up, and may not prepare or approve cards, undo, add people or change "
              "settings.",
    "bookkeeper": "A bookkeeper may prepare cards and look things up, and may not approve, undo, add people or "
                  "change settings.",
    "manager": "A manager may prepare and approve cards, undo, close periods, export and look things up, and may "
               "not add people or change settings.",
    "owner": "An owner may do everything, and nothing is blocked.",
}
ROLE_WORDS = " ".join(ROLE_SENTENCE.values())
OWNER_ROLE = "The owner role cannot be given by card. The role is viewer, bookkeeper or manager."


class AddPerson(Input):
    name: str = Field(min_length=1, max_length=100,
                      description="The person's name exactly as the owner wrote it.")
    role: Literal["viewer", "bookkeeper", "manager", "owner"] = Field(
        description="The person's role: viewer, bookkeeper, manager or owner. " + ROLE_WORDS)

    @field_validator("name", mode="before")
    @classmethod
    def _trim(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("role", mode="before")
    @classmethod
    def _not_owner(cls, v):
        # A card may grant only the rights below administer_users (the database refuses the rest), so the owner
        # role is refused here in its own words rather than half way through an approval.
        if v == "owner":
            raise Refusal(OWNER_ROLE, "invalid_field", field="role")
        return v

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding a person posts nothing, so it takes no date."""
        return True


def preview_add_person(ctx: Ctx, inp: AddPerson) -> Preview:
    credentials.refuse(inp.name)
    dialect.refuse_if_second_person(ctx, inp.name)  # the one-person rule on SQLite
    if _person_exists(ctx, inp.name):
        raise Refusal(f"A person called {inp.name} already exists.", "principal_exists")
    may, may_not = _ROLE_MAY[inp.role]
    sh = Shown(ctx.currency)
    sh.line("Name", inp.name)
    sh.line("Role", ROLE_DISPLAY[inp.role])
    sh.line("May", may)
    sh.line("May not", may_not)
    sh.book("Nothing is posted.")
    sh.title("Add a person")
    return Preview(sh.card(), state_token(inp.name, inp.role))


def read_set_add_person(ctx: Ctx, inp: AddPerson) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)]


def find_add_person(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key, m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if row is None:
        return None
    result = json.loads(row["result_json"])
    return Result(result.get("text") or "", result.get("data") or {})


def commit_add_person(ctx: Ctx, inp: AddPerson, key: str) -> Result:
    credentials.refuse(inp.name)
    dialect.refuse_if_second_person(ctx, inp.name)  # the one-person rule on SQLite
    if _person_exists(ctx, inp.name):
        raise Refusal(f"A person called {inp.name} already exists.", "principal_exists")
    pid = add_person(ctx.conn, inp.name, inp.role, ctx.company_id)
    audit(ctx, "add_person", "principal", pid, detail={"name": inp.name, "role": inp.role})
    return Result(f"Added {inp.name} as a {inp.role}.", {"name": inp.name, "role": inp.role})


ADD_PERSON = WriteContract("add_person", "core", "write",
                           "Add a person with one of four roles: viewer, bookkeeper, manager or owner. " + ROLE_WORDS,
                           AddPerson, preview=preview_add_person, commit=commit_add_person,
                           find_by_operation_key=find_add_person, read_set=read_set_add_person,
                           moves_money=False, no_date_reason={"en": "adding a person posts nothing."},
                           policy_class="ask")
