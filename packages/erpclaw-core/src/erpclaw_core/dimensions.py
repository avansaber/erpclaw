"""Tag kinds and values on ledger lines: resolution from the owner's words to rows, and the content-addressed set a
tagged line names.

The ledger validates every tagged line itself, so this module is core runtime code (no `OWNER_ONLY`): previews call
`validate` freely (it writes nothing) and commits resolve sets with `set_for`. Names are matched raw first, then once
normalised; a frozen value resolves (so it refuses as frozen) but never appears as a choice.
"""
from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import ledger, models as m
from .common import Ctx, Refusal, new_id, now
from .masters import normalise_name

MAX_DIMENSIONS_PER_LINE = 5
KIND_NAME_MAX = 40
VALUE_NAME_MAX = 40


def _kinds(ctx: Ctx) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(m.dimension_type).where(
        m.dimension_type.c.company_id == ctx.company_id)).mappings()]


def _choices(names: list[str]) -> list[dict]:
    return [{"label": n, "ref": n} for n in names]


def find_kind(ctx: Ctx, said: str) -> dict:
    """The company's tag kind the owner named: the raw name first, else the one name that normalises alike."""
    rows = _kinds(ctx)
    for row in rows:
        if row["name"] == said:
            return row
    want = normalise_name(said)
    matched = sorted(r["name"] for r in rows if normalise_name(r["name"]) == want)
    if len(matched) == 1:
        return next(r for r in rows if r["name"] == matched[0])
    if matched:
        raise Refusal(f"More than one tag kind matches '{said}': {', '.join(matched)}. Which one?",
                      "dimension_kind_ambiguous", options=matched, choices=_choices(matched))
    names = sorted(r["name"] for r in rows)
    raise Refusal(f"I can't find a tag kind called '{said}'.", "dimension_kind_unknown", options=names,
                  choices=_choices(names))


def _values(ctx: Ctx, kind_id: str) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(m.dimension_value).where(
        m.dimension_value.c.company_id == ctx.company_id, m.dimension_value.c.type_id == kind_id)).mappings()]


def find_value(ctx: Ctx, kind: dict, said: str) -> dict:
    """The value of one kind the owner named, live or frozen (frozen values resolve so `validate` refuses them as
    frozen, but they never appear as choices)."""
    rows = _values(ctx, kind["id"])
    for row in rows:
        if row["name"] == said:
            return row
    want = normalise_name(said)
    matched = sorted(r["name"] for r in rows if normalise_name(r["name"]) == want)
    if len(matched) == 1:
        return next(r for r in rows if r["name"] == matched[0])
    if matched:
        raise Refusal(f"More than one '{kind['name']}' tag matches '{said}': {', '.join(matched)}. Which one?",
                      "dimension_value_ambiguous", options=matched, choices=_choices(matched))
    live = sorted(r["name"] for r in rows if not r["frozen"])
    raise Refusal(f"I can't find a '{kind['name']}' tag called '{said}'.", "dimension_value_unknown", options=live,
                  choices=_choices(live))


def validate(ctx: Ctx, mapping: dict[str, str] | None) -> dict[str, dict]:
    """Each pair resolved to its kind's stored name and its value row. `None` or `{}` is untagged (`{}`). Writes
    nothing, so previews call it freely."""
    if not mapping:
        return {}
    if len(mapping) > MAX_DIMENSIONS_PER_LINE:
        raise Refusal("A ledger line carries at most 5 tags.", "too_many_dimensions")
    out: dict[str, dict] = {}
    for said_kind, said_value in mapping.items():
        kind = find_kind(ctx, said_kind)
        value = find_value(ctx, kind, said_value)
        if value["frozen"]:
            raise Refusal(f"'{value['name']}' ({kind['name']}) is frozen; no new posting can use it.",
                          "dimension_value_frozen")
        out[kind["name"]] = value
    return out


def set_for(ctx: Ctx, mapping: dict[str, str] | None) -> str | None:
    """The id of the one set row for this mapping, selected or inserted (two commits racing on a new set share the
    row); `None` when the mapping is empty. Runs in commit (and in `post`) only, never in a preview."""
    resolved = validate(ctx, mapping)
    if not resolved:
        return None
    content = ledger.dimension_content({name: row["id"] for name, row in resolved.items()})
    digest = ledger.dimension_digest(content)
    ds = m.dimension_set
    found = ctx.conn.execute(select(ds.c.id).where(
        ds.c.company_id == ctx.company_id, ds.c.digest == digest)).scalar_one_or_none()
    if found is not None:
        return found
    ctx.conn.execute(pg_insert(ds).values(id=new_id(), company_id=ctx.company_id, content=content,
                                         digest=digest, created_at=now()).on_conflict_do_nothing())
    return ctx.conn.execute(select(ds.c.id).where(
        ds.c.company_id == ctx.company_id, ds.c.digest == digest)).scalar_one()


def card_tags(mapping: dict[str, str]) -> str:
    """Tags for a card row: `Department: Sales, Project: Harbor`, kinds sorted A to Z."""
    return ", ".join(f"{kind}: {mapping[kind]}" for kind in sorted(mapping))


def names_of(ctx: Ctx, set_ids) -> dict[str, dict[str, str]]:
    """Each stored set back as the mapping a posting line takes: kind name to value name, keyed by set id.
    The reversal reads its lines' sets the same way. Writes nothing, so previews and read sets call it freely;
    a set the books do not hold is a missing key, like the ledger's read."""
    wanted = sorted({sid for sid in set_ids if sid is not None})
    if not wanted:
        return {}
    ds = m.dimension_set
    contents = dict(ctx.conn.execute(select(ds.c.id, ds.c.content).where(
        ds.c.company_id == ctx.company_id, ds.c.id.in_(wanted))).all())
    want = {vid for content in contents.values() for vid in json.loads(content).values()}
    names: dict[str, str] = {}
    if want:
        names = dict(ctx.conn.execute(select(m.dimension_value.c.id, m.dimension_value.c.name).where(
            m.dimension_value.c.company_id == ctx.company_id,
            m.dimension_value.c.id.in_(sorted(want)))).all())
    return {sid: {kind: names[vid] for kind, vid in json.loads(content).items()}
            for sid, content in contents.items()}
