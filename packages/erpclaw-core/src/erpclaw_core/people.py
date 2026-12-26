"""What happened and who may act: the audit read and the person list, and the cards that change a person's role
or remove a person.

Both reads need administer_users beyond the view every read needs, and are offered only to a holder of it. The two
cards are approved by a holder of administer_users (core_declarations.RIGHTS) and commit under the runtime role:
they update a person's `disabled` flag and `grants_version`, and delete and insert grant rows; they never delete a
person. A removal disables the person, ends their sessions and sign-in codes and revokes every right in every
company, in the approval's transaction. Each card moves the person's grants version once, after the grant rows
change, so every waiting card the person prepared can no longer be approved. The person named owner keeps every
right, and nobody changes or removes themselves: the preparer at the preview, the approver at the commit. A card
never gives the owner role: the database lets a card grant only the rights below administer_users.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator
from sqlalchemy import func, or_, select, update
from sqlalchemy.engine import Connection

from . import models as m
from . import principals as pr
from .administration import ROLE_DISPLAY, ROLES, _ROLE_MAY, _cancel_codes, end_sessions
from .common import Ctx, Refusal, audit
from .contracts import Contract, Input, Preview, Result, Shown, WriteContract
from .ledger import _for_update

AUDIT_PAGE_SIZE = 25
CARD_ROLES = ("viewer", "bookkeeper", "manager")
OWNER_ROLE = "The owner role cannot be given by card. The role is viewer, bookkeeper or manager."
PERSON_DOCUMENT = "principal"  # the document type of the audit rows about persons


# --- finding a person -------------------------------------------------------------------------------------------

def _person_id(conn: Connection, name: str) -> str | None:
    """The person a name means: the exact name, else the one name equal without letter case, compared in Python
    (SQL never folds case); None when there is none or more than one."""
    rows = conn.execute(select(m.principal.c.id, m.principal.c.name)).all()
    found = [r.id for r in rows if r.name == name]
    if not found:
        want = name.lower()
        found = [r.id for r in rows if r.name.lower() == want]
    return found[0] if len(found) == 1 else None


def _role_of(permissions) -> str:
    """The role whose rights are exactly these, else 'custom' (no role is stored: it is read from the grants)."""
    have = set(permissions)
    for role, rights in ROLES.items():
        if set(rights) == have:
            return role
    return "custom"


def _rights_here(conn: Connection, principal_id: str, company_id: str) -> set[str]:
    g = m.principal_grant
    return set(conn.execute(select(g.c.permission).where(
        g.c.principal_id == principal_id, g.c.company_id == company_id)).scalars())


def role_here(conn: Connection, principal_id: str, company_id: str) -> str:
    """The role of a person on this company: viewer, bookkeeper, manager, owner, or 'custom'."""
    return _role_of(_rights_here(conn, principal_id, company_id))


def _display(role: str) -> str:
    return ROLE_DISPLAY.get(role, "Custom")


def _self_id(ctx: Ctx, *, at_commit: bool) -> str | None:
    """Who may not be the person on the card: the preparer at the preview, the approver at the commit."""
    if at_commit:
        from .approvals import approver

        who = approver(ctx)
        return who["id"] if who is not None else None
    return ctx.extra.get("preparer_id")


def _checked(ctx: Ctx, name: str, *, removing: bool, role: str | None = None,
             at_commit: bool = False) -> tuple[dict, str]:
    """The person's row and their role on this company, after the refusals in their order: no such person, a person
    already removed, the owner, oneself, and (for a change) the role they already have. At the commit the row is
    taken FOR UPDATE first, so the checks and the writes see one state."""
    pid = _person_id(ctx.conn, name)
    if pid is None:
        raise Refusal(f"There is no person called {name}.", "no_principal")
    q = select(m.principal).where(m.principal.c.id == pid)
    p = dict(ctx.conn.execute(_for_update(ctx, q) if at_commit else q).mappings().one())
    if p["disabled"]:
        if removing:
            raise Refusal(f"{p['name']} is already removed.", "person_removed")
        raise Refusal(f"{p['name']} has been removed, so their role cannot change.", "person_removed")
    if p["name"] == pr.OWNER:
        raise Refusal("The owner cannot be removed." if removing else "The owner keeps every right.",
                      "owner_change")
    if p["id"] == _self_id(ctx, at_commit=at_commit):
        raise Refusal("You cannot remove yourself." if removing else "You cannot change your own role.",
                      "self_change")
    now_role = _role_of(_rights_here(ctx.conn, p["id"], ctx.company_id))
    if role is not None and now_role == role:
        raise Refusal(f"{p['name']} is already a {role}.", "role_unchanged")
    return p, now_role


def _bump(ctx: Ctx, p: dict) -> None:
    """One move of the person's grants version, after their grant rows changed: every card they prepared and that
    still waits can no longer be approved."""
    ctx.conn.execute(update(m.principal).where(m.principal.c.id == p["id"]).values(
        grants_version=p["grants_version"] + 1))


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _read_set(ctx: Ctx, inp) -> list[tuple[str, str]]:
    pid = _person_id(ctx.conn, inp.name)
    return [("principal", pid)] if pid is not None else []


def _committed(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key, m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if row is None:
        return None
    result = json.loads(row["result_json"])
    return Result(result.get("text") or "", result.get("data") or {})


class _PersonName(Input):
    name: str = Field(min_length=1, max_length=100, description="The person's name exactly as the owner wrote it.")

    @field_validator("name", mode="before")
    @classmethod
    def _trim(cls, v):
        return v.strip() if isinstance(v, str) else v

    def takes_no_date(self, ctx: Ctx) -> bool:
        """A change of who may act posts nothing, so it takes no date."""
        return True


# --- change_person ----------------------------------------------------------------------------------------------

class ChangePerson(_PersonName):
    role: Literal["viewer", "bookkeeper", "manager"] = Field(
        description="The person's new role in this company: viewer, bookkeeper or manager.")

    @field_validator("role", mode="before")
    @classmethod
    def _not_owner(cls, v):
        # A card may grant only the rights below administer_users (the database refuses the rest), so the owner
        # role is refused here in its own words rather than half way through an approval.
        if v == "owner":
            raise Refusal(OWNER_ROLE, "invalid_field", field="role")
        return v


def preview_change_person(ctx: Ctx, inp: ChangePerson) -> Preview:
    p, now_role = _checked(ctx, inp.name, removing=False, role=inp.role)
    may, may_not = _ROLE_MAY[inp.role]
    sh = Shown(ctx.currency)
    sh.line("Name", p["name"])
    sh.line("Role now", _display(now_role))
    sh.line("New role", _display(inp.role))
    sh.line("May", may)
    sh.line("May not", may_not)
    sh.line("Waiting cards", "Cards they prepared that still wait can no longer be approved.")
    sh.book("Nothing is posted.")
    sh.title("Change a person's role")
    return Preview(sh.card(), _token(p["id"], p["grants_version"], now_role, inp.role))


def commit_change_person(ctx: Ctx, inp: ChangePerson, key: str) -> Result:
    p, old = _checked(ctx, inp.name, removing=False, role=inp.role, at_commit=True)
    g = m.principal_grant
    have = _rights_here(ctx.conn, p["id"], ctx.company_id)
    want = ROLES[inp.role]
    extra = sorted(have - set(want))
    if extra:
        ctx.conn.execute(g.delete().where(g.c.principal_id == p["id"], g.c.company_id == ctx.company_id,
                                          g.c.permission.in_(extra)))
    for permission in want:
        if permission not in have:
            ctx.conn.execute(g.insert().values(principal_id=p["id"], company_id=ctx.company_id,
                                               permission=permission))
    _bump(ctx, p)
    audit(ctx, "change_person", PERSON_DOCUMENT, p["id"],
          detail={"name": p["name"], "old_role": old, "role": inp.role})
    return Result(f"Changed {p['name']} to {inp.role}.", {"name": p["name"], "role": inp.role})


CHANGE_PERSON = WriteContract("change_person", "core", "write",
                              "Change a person's role in this company to viewer, bookkeeper or manager. The owner "
                              "keeps every right, and nobody changes their own role.",
                              ChangePerson, preview=preview_change_person, commit=commit_change_person,
                              find_by_operation_key=_committed, read_set=_read_set, moves_money=False,
                              no_date_reason={"en": "changing a person's role posts nothing."},
                              policy_class="ask")


# --- remove_person ----------------------------------------------------------------------------------------------

class RemovePerson(_PersonName):
    pass


def preview_remove_person(ctx: Ctx, inp: RemovePerson) -> Preview:
    p, now_role = _checked(ctx, inp.name, removing=True)
    sh = Shown(ctx.currency)
    sh.line("Name", p["name"])
    sh.line("Role now", _display(now_role))
    sh.line("After", "Signed out, with no rights in any company. Their name stays taken.")
    sh.line("Waiting cards", "Cards they prepared that still wait can no longer be approved.")
    sh.book("Nothing is posted.")
    sh.title("Remove a person")
    return Preview(sh.card(), _token(p["id"], p["grants_version"], now_role, "removed"))


def commit_remove_person(ctx: Ctx, inp: RemovePerson, key: str) -> Result:
    p, _ = _checked(ctx, inp.name, removing=True, at_commit=True)
    ctx.conn.execute(update(m.principal).where(m.principal.c.id == p["id"]).values(disabled=True))
    end_sessions(ctx.conn, p["id"], "disabled", ctx.actor)
    _cancel_codes(ctx.conn, p, ctx.actor, unexpired_only=False)
    ctx.conn.execute(m.principal_grant.delete().where(m.principal_grant.c.principal_id == p["id"]))
    _bump(ctx, p)
    audit(ctx, "remove_person", PERSON_DOCUMENT, p["id"], detail={"name": p["name"], "removed": True})
    return Result(f"Removed {p['name']}.", {"name": p["name"], "removed": True})


REMOVE_PERSON = WriteContract("remove_person", "core", "write",
                              "Remove a person: they are signed out and lose every right in every company. Nothing "
                              "of theirs is deleted, and their name stays taken. The owner cannot be removed, and "
                              "nobody removes themselves.",
                              RemovePerson, preview=preview_remove_person, commit=commit_remove_person,
                              find_by_operation_key=_committed, read_set=_read_set, moves_money=False,
                              no_date_reason={"en": "removing a person posts nothing."},
                              policy_class="ask")


# --- the two reads ----------------------------------------------------------------------------------------------

def _may_administer(ctx: Ctx, words: str) -> None:
    """The door checks only view on reads, so these reads check administer_users themselves."""
    who = ctx.conn.execute(select(m.principal).where(m.principal.c.name == ctx.actor)).mappings().first()
    if who is None or who["disabled"] or not pr.holds(ctx.conn, who["id"], ctx.company_id, "administer_users"):
        raise Refusal(words, "forbidden")


class ListPersons(Input):
    pass


def list_persons(ctx: Ctx, inp: ListPersons) -> Result:
    """Every person with their role on this company, read from their rights, and whether they were removed. No
    token, code or session is read."""
    _may_administer(ctx, "You may not list this company's people.")
    p, g = m.principal, m.principal_grant
    rights: dict[str, set[str]] = {}
    for pid, permission in ctx.conn.execute(select(g.c.principal_id, g.c.permission).where(
            g.c.company_id == ctx.company_id)):
        rights.setdefault(pid, set()).add(permission)
    rows = ctx.conn.execute(select(p.c.id, p.c.name, p.c.disabled).order_by(p.c.created_at, p.c.id)).all()
    persons = [{"name": r.name, "role": _role_of(rights.get(r.id, ())), "disabled": bool(r.disabled)}
               for r in rows]
    lines = [f"People: {len(persons)}."]
    for person in persons:
        lines.append(f"{person['name']}: " + ("removed" if person["disabled"] else _display(person["role"])))
    return Result("\n".join(lines), {"persons": persons})


LIST_PERSONS = Contract("list_persons", "core", "read",
                        "List the people of these books: each one's role in this company, and whether they were "
                        "removed.",
                        ListPersons, run=list_persons)


class ListAudit(Input):
    from_: date | None = Field(default=None, alias="from", description="The first day covered, YYYY-MM-DD.")
    to: date | None = Field(default=None, description="The last day covered, YYYY-MM-DD.")
    person: str | None = Field(default=None, min_length=1, max_length=100,
                               description="Only what this person did, by name.")
    action: str | None = Field(default=None, min_length=1, max_length=100,
                               description="Only this action, for example change_person or commit:create_invoice.")
    document_type: str | None = Field(default=None, min_length=1, max_length=40,
                                      description="Only rows about this kind of document, for example sales_invoice "
                                                  "or principal (a person).")
    page: int = Field(default=1, ge=1, le=1000000, description="Page number requested; the first page is 1.")


def _day_start(day: date, zone) -> datetime:
    return datetime.combine(day, time.min, zone)


def _stamp(at: datetime) -> str:
    aware = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _detail(raw: str | None):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _detail_text(detail) -> str:
    if isinstance(detail, dict):
        return ", ".join(f"{k}: {v if isinstance(v, (str, int, float, bool)) or v is None else json.dumps(v)}"
                         for k, v in detail.items())
    return str(detail)


def list_audit(ctx: Ctx, inp: ListAudit) -> Result:
    """The audit trail, newest first, a page at a time: time, person, action, document and detail as each was
    written; nothing is added to any row. This company's rows, and every row about a person, wherever it was
    written (some person rows sit on the first company). The person filter matches the actor of each row."""
    _may_administer(ctx, "You may not read this company's audit trail.")
    a = m.audit_log
    where = [or_(a.c.company_id == ctx.company_id, a.c.document_type == PERSON_DOCUMENT)]
    if inp.person is not None:
        pid = _person_id(ctx.conn, inp.person)
        name = ctx.conn.execute(select(m.principal.c.name).where(m.principal.c.id == pid)).scalar() \
            if pid is not None else None
        where.append(a.c.actor == (name or inp.person))
    if inp.action is not None:
        where.append(a.c.action == inp.action)
    if inp.document_type is not None:
        where.append(a.c.document_type == inp.document_type)
    zone_name = ctx.extra.get("time_zone")
    zone = ZoneInfo(zone_name) if zone_name else timezone.utc
    if inp.from_ is not None:
        where.append(a.c.at >= _day_start(inp.from_, zone))
    if inp.to is not None and inp.to < date.max:  # the last day there is bounds nothing
        where.append(a.c.at < _day_start(inp.to + timedelta(days=1), zone))
    total = ctx.conn.execute(select(func.count()).select_from(a).where(*where)).scalar_one()
    found = ctx.conn.execute(select(a.c.at, a.c.actor, a.c.action, a.c.document_type, a.c.document_id,
                                    a.c.detail).where(*where).order_by(a.c.at.desc(), a.c.id.desc())
                             .offset((inp.page - 1) * AUDIT_PAGE_SIZE).limit(AUDIT_PAGE_SIZE)).mappings().all()
    rows = [{"time": _stamp(r["at"]), "person": r["actor"], "action": r["action"],
             "document_type": r["document_type"], "document_id": r["document_id"], "detail": _detail(r["detail"])}
            for r in found]
    if total == 0:
        lines = ["Nothing in the audit trail matches."]
    elif not rows:
        lines = [f"There are no rows on page {inp.page}."]
    else:
        lines = [f"Audit trail, newest first, page {inp.page}:"]
    lines.append(f"Total rows: {total}.")
    for row in rows:
        line = f"{row['time']} {row['person']}: {row['action']}"
        if row["document_type"]:
            line += f" on {row['document_type']} {row['document_id'] or ''}".rstrip()
        if row["detail"] is not None:
            line += f" ({_detail_text(row['detail'])})"
        lines.append(line)
    if inp.page * AUDIT_PAGE_SIZE < total:
        lines.append(f"Ask for page {inp.page + 1} to see more.")
    return Result("\n".join(lines), {"count": total, "page": inp.page, "rows": rows})


LIST_AUDIT = Contract("list_audit", "core", "read",
                      "List what happened in these books, newest first, 25 rows a page: the time, the person, the "
                      "action, the document and its details. Filter by days (from, to), person, action or "
                      "document type.",
                      ListAudit, run=list_audit)

CONTRACTS = [LIST_PERSONS, LIST_AUDIT, CHANGE_PERSON, REMOVE_PERSON]
