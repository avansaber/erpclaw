"""Tag kinds and values on ledger lines: resolution from the owner's words to rows, and the content-addressed set a
tagged line names.

The ledger validates every tagged line itself, so this module is core runtime code (no `OWNER_ONLY`): previews call
`validate` freely (it writes nothing) and commits resolve sets with `set_for`. Names are matched raw first, then once
normalised; a frozen value resolves (so it refuses as frozen) but never appears as a choice.
"""
from __future__ import annotations

import json

from sqlalchemy import select

from . import dialect, ledger, models as m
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
    ctx.conn.execute(dialect.insert_on_conflict_do_nothing(ctx, ds).values(
        id=new_id(), company_id=ctx.company_id, content=content, digest=digest, created_at=now()))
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


# --- a name that is a tag, and a line without its tag ---------------------------------------------------------------

#: The postings whose lines a person tags on a card: invoices, bills, expenses and journals. A tag that the program
#: puts on postings of its own (the asset of a depreciation) is not a tag that the books ask for.
TAGGED_BY_PERSON = ("sales_invoice", "supplier_bill", "supplier_expense", "journal")
#: The documents whose last posting of the same party the card compares with, and their word.
LAST_DOCUMENT = {"sales_invoice": "invoice", "supplier_bill": "bill"}
#: Where a preview leaves the sentence for the answer after the Yes; the approval adds it to that answer.
AFTER_YES = "said_after_yes"


def any_kind(ctx: Ctx) -> bool:
    """Whether the company has a tag kind."""
    return ctx.conn.execute(select(m.dimension_type.c.id).where(
        m.dimension_type.c.company_id == ctx.company_id).limit(1)).first() is not None


def _live_tags(ctx: Ctx) -> list[tuple[str, str]]:
    """Every live tag value of the company as (value, kind)."""
    dv, dt = m.dimension_value, m.dimension_type
    rows = ctx.conn.execute(select(dv.c.name, dt.c.name).join(dt, (dt.c.id == dv.c.type_id) & (
        dt.c.company_id == ctx.company_id)).where(dv.c.company_id == ctx.company_id, dv.c.frozen.is_(False))).all()
    return [(value, kind) for value, kind in rows]


def named_tags(ctx: Ctx, said: str) -> list[tuple[str, str]]:
    """The live tag values whose names hold every sent word, by the strict match of a landing: (value, kind), A to Z."""
    from .masters import _holds

    return sorted((value, kind) for value, kind in _live_tags(ctx) if _holds(said, value, False))


def near_tags(ctx: Ctx, said: str, *, as_filter: bool = False) -> list[tuple[str, str]]:
    """The live tag values whose names come near what was said, by the rule that customer names use; for the filter
    of a list also a value that holds the filter text: (value, kind), A to Z."""
    from .masters import _alike, filter_matches

    return sorted((value, kind) for value, kind in _live_tags(ctx)
                  if _alike(said, value, True) or (as_filter and filter_matches(said, name=value)))


def not_a_master(ctx: Ctx, said: str, what: str, *, as_filter: bool = False) -> str | None:
    """The sentence for a customer, supplier or item name that the books do not hold, when one or two live tag
    values hold the name: they are tags, and the list by tag shows their lines. When no tag holds the words, one or
    two tags with a near name are named the same way. None otherwise."""
    from .core_contracts import say

    hits = named_tags(ctx, said)
    if hits:
        if len(hits) == 1:
            [(value, kind)] = hits
            return say("tag_not_master", tag=value, kind=kind, article="an" if what == "item" else "a", what=what)
        if len(hits) == 2:
            return say("tags_not_master", tags=" and ".join(f"{value} ({kind})" for value, kind in hits),
                       plural=f"{what}s")
        return None
    near = near_tags(ctx, said, as_filter=as_filter)
    if len(near) == 1:
        [(value, kind)] = near
        return say("tag_near_master", tag=value, kind=kind)
    if len(near) == 2:
        return say("tags_near_master", tags=" and ".join(f"{value} ({kind})" for value, kind in near))
    return None


def kinds_in_use(ctx: Ctx) -> list[str]:
    """The tag kinds that stand on a line of an invoice, a bill, an expense or a journal, A to Z."""
    le, p, ds = m.ledger_entry, m.posting, m.dimension_set
    used = (select(le.c.dimension_set_id).join(p, (p.c.id == le.c.posting_id) & (p.c.company_id == ctx.company_id))
            .where(le.c.company_id == ctx.company_id, le.c.dimension_set_id.is_not(None),
                   p.c.voucher_type.in_(TAGGED_BY_PERSON)))
    contents = ctx.conn.execute(select(ds.c.content).where(ds.c.company_id == ctx.company_id,
                                                           ds.c.id.in_(used))).scalars()
    return sorted({kind for content in contents for kind in json.loads(content)})


def _last_tags(ctx: Ctx, voucher_type: str, party_id: str) -> dict[str, list[str]]:
    """The tags on the lines of the last posted document of this type for the party, kind to its values in line
    order; a document that was reversed does not count."""
    le, p = m.ledger_entry, m.posting
    reversed_ids = select(p.c.reverses_posting_id).where(p.c.company_id == ctx.company_id,
                                                         p.c.reverses_posting_id.is_not(None))
    of_party = select(le.c.posting_id).where(le.c.company_id == ctx.company_id, le.c.party_id == party_id)
    last = ctx.conn.execute(select(p.c.id).where(
        p.c.company_id == ctx.company_id, p.c.voucher_type == voucher_type, p.c.reverses_posting_id.is_(None),
        p.c.id.in_(of_party), p.c.id.not_in(reversed_ids)).order_by(
        p.c.posting_date.desc(), p.c.seq.desc()).limit(1)).scalar_one_or_none()
    if last is None:
        return {}
    set_ids = list(ctx.conn.execute(select(le.c.dimension_set_id).where(
        le.c.company_id == ctx.company_id, le.c.posting_id == last, le.c.dimension_set_id.is_not(None))
        .order_by(le.c.line_no)).scalars())
    named = names_of(ctx, set_ids)
    out: dict[str, list[str]] = {}
    for sid in set_ids:
        for kind, value in named.get(sid, {}).items():
            if value not in out.setdefault(kind, []):
                out[kind].append(value)
    return out


def _joined(words: list[str], word: str = "") -> str:
    """"A", "A and B", "A, B and C"; with a word, "A, no B and no C"."""
    return words[0] if len(words) == 1 else f", {word}".join(words[:-1]) + f" and {word}" + words[-1]


def untagged(ctx: Ctx, card, lines, *, party: dict | None = None, last: str | None = None, quiet: bool = False):
    """The row, the sentence and the warning about a document without the tags the books use; returns the card.

    `lines` are the lines of the document as (account id, tags): tags kind name to value, and an account of None
    for a line that is income or cost by its kind (an invoice line). When the books tag lines of invoices, bills,
    expenses or journals and no income or cost line here has a tag, the card gets the row "Tags" and the answer
    after the Yes one sentence (`AFTER_YES`); `quiet` keeps the row back when another row of the card already
    speaks of it, and the sentence still comes. With `party` and `last` (a voucher type of `LAST_DOCUMENT`): when the last posted document of that party
    had a tag kind that no line here has, one warning. A row or a warning comes only when the card has room."""
    from .contracts import card_has_room
    from .core_contracts import say

    used = kinds_in_use(ctx)
    if not used:
        return card
    lines = [(account, dict(tags or {})) for account, tags in lines]
    ids = sorted({account for account, _ in lines if account is not None})
    roots = dict(ctx.conn.execute(select(m.account.c.id, m.account.c.root_type).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id.in_(ids))).all()) if ids else {}
    counted = [tags for account, tags in lines if account is None or roots.get(account) in ("income", "expense")]
    if counted and not any(counted):
        if not quiet and card_has_room(card.as_dict(), 1):
            card.lines.append(("Tags", say("untagged_row", kinds=_joined(used))))
        ctx.extra[AFTER_YES] = say("untagged_after", missing=_joined([f"{k} tag" for k in used], "no "))
    if party is not None and last is not None:
        had = _last_tags(ctx, last, party["id"])
        present = {kind for _, tags in lines for kind in tags}
        gone = [kind for kind in sorted(had) if kind not in present]
        if gone and card_has_room(card.as_dict(), 0):
            card.warnings.append(say(
                "untagged_last", document=LAST_DOCUMENT[last], party=party["name"],
                tags=", ".join(f"{kind}: {_joined(had[kind])}" for kind in gone),
                missing=_joined([f"{kind} tag" for kind in gone], "no ")))
    return card
