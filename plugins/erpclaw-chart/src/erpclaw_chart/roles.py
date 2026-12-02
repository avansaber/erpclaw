"""One account's role, checked in one place.

`change_account` and `insert_accounts` both send a role through
`check_role`, so every caller refuses the same rows with the same words.
The list of roles many accounts may hold stays beside the chart's add and
change code (`chart.MULTI_ACCOUNT_ROLES`).
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.ledger import ROLE_WORDS

from . import chart


def _role_words(role: str) -> str:
    """A role in the owner's words, or its name when it has none."""
    return ROLE_WORDS.get(role, role)


def check_role(ctx: Ctx, account: dict, role: str) -> str:
    """The stripped role after the checks; refuses what the books cannot hold.

    `account` is a books row, or a planned row with `id` None and the root
    its parent gives it. Checks in order: the account is a leaf and not
    frozen; the role is one the books know; the role's root and side fit
    the account; no other live leaf holds a role only one may hold.
    """
    name = role.strip()
    number, title = account["number"], account["name"]
    if account.get("is_group"):
        raise Refusal(f"{number} {title} is a group account; only a leaf account holds a role.",
                      "group_account")
    if account.get("frozen"):
        raise Refusal(f"{number} {title} is frozen.", "frozen_account")
    known = ctx.conn.execute(select(m.account_role).where(
        m.account_role.c.name == name)).mappings().first()
    if known is None:
        names = list(ctx.conn.execute(select(m.account_role.c.name).order_by(
            m.account_role.c.name)).scalars())
        raise Refusal(f"I can't find a role called '{role}'.", "role_unknown",
                      options=names, field="role",
                      choices=[{"label": entry, "ref": entry} for entry in names])
    side = account.get("normal_side")
    if side is None:
        side = "debit" if account["root_type"] in m.DEBIT_ROOTS else "credit"
    if ((known["root_type"] is not None and known["root_type"] != account["root_type"]) or
            (known["normal_side"] is not None and known["normal_side"] != side)):
        article = "an" if known["root_type"][0] in "aeiou" else "a"
        raise Refusal(f"The {_role_words(name)} role needs {article} {known['root_type']}, "
                      f"{known['normal_side']}-normal account; {number} {title} is "
                      f"{account['root_type']}, {side}-normal.", "role_account_mismatch")
    if name not in chart.MULTI_ACCOUNT_ROLES:
        query = select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.account_type == name,
            m.account.c.is_group.is_(False), m.account.c.frozen.is_(False))
        if account.get("id") is not None:
            query = query.where(m.account.c.id != account["id"])
        other = ctx.conn.execute(query.order_by(m.account.c.number)).mappings().first()
        if other is not None:
            raise Refusal(f"{other['number']} {other['name']} already holds the {_role_words(name)} role, "
                          "and only one account may hold it.", f"several_{name}_accounts")
    return name
